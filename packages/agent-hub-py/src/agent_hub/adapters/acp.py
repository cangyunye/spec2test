"""ACP adapter built on the official agent-client-protocol SDK."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import acp
from acp import schema

from ..models import AgentInfo, Event, ModelInfo, TurnResult
from ..permissions import PermissionPolicy, compile_mode_table
from .base import AdapterSession, AgentAdapter, EventSink

_NATIVE_MODE = {
    "plan": "plan",
    "scope": "build",
    "build": "build",
    "auto": "build",
}


class _AcpSession(AdapterSession):
    def __init__(self, adapter: "AcpAdapter", cwd: str, policy: PermissionPolicy, env: dict[str, str] | None = None) -> None:
        super().__init__(policy)
        self.adapter = adapter
        self.cwd = cwd
        self.extra_env = env or {}
        self.session_id = ""
        self._conn: acp.ClientSideConnection | None = None
        self._stack = AsyncExitStack()
        self._proc: Any = None
        self._text: list[str] = []
        self._events: list[Event] = []
        self._on_event: EventSink | None = None
        self._replaying = False
        self.models: list[ModelInfo] = []
        self.modes: list[str] = []
        self.capabilities: dict[str, Any] = {}
        self.agent_info: dict[str, Any] = {}
        self.interactions: list[dict[str, Any]] = []
        self._timed_out = False

    # -- lifecycle -----------------------------------------------------
    async def start(self, *, model: str | None, mode: str | None, load: str | None) -> None:
        env = dict(os.environ)
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(self.policy.opencode_config(), ensure_ascii=False)
        env.update(self.adapter.env or {})
        env.update(self.extra_env)
        command, *args = self.adapter.command
        self._conn, self._proc = await self._stack.enter_async_context(
            acp.spawn_agent_process(self, command, *args, cwd=self.cwd, env=env)
        )
        init = await self._conn.initialize(
            acp.PROTOCOL_VERSION,
            client_info=schema.Implementation(name="agent-hub", version="0.1.0"),
        )
        self.capabilities = init.agent_capabilities.model_dump(by_alias=True, exclude_none=True)
        if init.agent_info:
            self.agent_info = init.agent_info.model_dump(by_alias=True, exclude_none=True)
        if load and self.capabilities.get("loadSession"):
            self._replaying = True
            try:
                resp = await self._conn.load_session(cwd=self.cwd, session_id=load, mcp_servers=[])
            finally:
                self._replaying = False
            self.session_id = load
            self._absorb(resp)
        else:
            new = await self._conn.new_session(cwd=self.cwd, mcp_servers=[])
            self.session_id = new.session_id
            self._absorb(new)
        if model:
            await self.set_model(model)
        target_mode = mode or _NATIVE_MODE.get(self.policy.mode.value)
        if target_mode and (not self.modes or target_mode in self.modes):
            await self.set_mode(target_mode)

    def _absorb(self, resp: Any) -> None:
        for opt in getattr(resp, "config_options", None) or []:
            if getattr(opt, "id", None) == "model" or getattr(opt, "category", None) == "model":
                self.models = [
                    ModelInfo(id=o.value, name=o.name, description=getattr(o, "description", None))
                    for o in getattr(opt, "options", [])
                ]
        modes = getattr(resp, "modes", None)
        if modes is not None:
            self.modes = [m.id for m in modes.available_modes]

    # -- client callbacks ---------------------------------------------
    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        kind = getattr(update, "session_update", type(update).__name__)
        if kind == "agent_message_chunk":
            text = getattr(getattr(update, "content", None), "text", "") or ""
            if text:
                self._text.append(text)
                self._emit(Event("message", text))
        elif kind == "agent_thought_chunk":
            self._emit(Event("thought"))
        elif kind == "tool_call":
            self._emit(
                Event(
                    "tool_call",
                    data={
                        "id": getattr(update, "tool_call_id", ""),
                        "title": getattr(update, "title", ""),
                        "kind": getattr(update, "kind", None),
                        "status": getattr(update, "status", None),
                    },
                )
            )
        elif kind == "tool_call_update":
            self._emit(
                Event(
                    "tool_call",
                    data={
                        "id": getattr(update, "tool_call_id", ""),
                        "title": getattr(update, "title", None),
                        "status": getattr(update, "status", None),
                    },
                )
            )
        elif kind == "config_option_update":
            self._absorb(update)
            self._emit(Event("meta", data={"event": kind}))
        elif kind == "user_message_chunk":
            self._emit(Event("user_message", text=getattr(getattr(update, "content", None), "text", "") or ""))
        else:
            self._emit(Event("meta", data={"event": kind}))

    def _emit(self, event: Event) -> None:
        self._events.append(event)
        if self._on_event and not self._replaying:
            self._on_event(event)

    async def request_permission(
        self, session_id: str, tool_call: Any, options: list[Any], **kwargs: Any
    ) -> schema.RequestPermissionResponse:
        kind = getattr(tool_call, "kind", None)
        action = PermissionPolicy.action_from_acp_kind(kind)
        locations = getattr(tool_call, "locations", None) or []
        path = locations[0].path if locations else None
        decision = self.policy.decide(action, path)
        entry = {
            "tool": getattr(tool_call, "title", None) or getattr(tool_call, "name", None),
            "action": action,
            "path": path,
            "rule": decision.rule,
        }
        if decision.allowed is True:
            self.policy.record(action, path, decision, "policy")
            self.interactions.append({**entry, "answer": "allow", "source": "policy"})
            return _permission_response(options, "allow_once")
        if decision.allowed is False:
            self.policy.record(action, path, decision, "policy")
            self.interactions.append({**entry, "answer": "deny", "source": "policy"})
            return _permission_response(options, "reject_once")
        answer = await self.ask(
            "permission",
            f"{entry['tool'] or action}: {path or ''}".strip(),
            [o.kind for o in options],
            tool_call=entry,
        )
        self.interactions.append({**entry, "answer": answer, "source": "user"})
        return _permission_response(options, answer)

    async def read_text_file(self, session_id: str, path: str, line: int | None = None, limit: int | None = None, **kwargs: Any) -> Any:
        decision = self.policy.decide("read", path)
        if not decision.allowed:
            self.policy.record("read", path, decision, "policy")
            raise acp.RequestError(-32001, f"read denied by {self.policy.mode.value} mode: {path}")
        try:
            content = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise acp.RequestError(-32002, f"cannot read {path}: {exc}") from exc
        if line or limit:
            lines = content.splitlines(keepends=True)
            start = max((line or 1) - 1, 0)
            content = "".join(lines[start : start + limit] if limit else lines[start:])
        return schema.ReadTextFileResponse(content=content)

    async def write_text_file(self, session_id: str, path: str, content: str, **kwargs: Any) -> Any:
        decision = self.policy.decide("write", path)
        if decision.allowed is not True:
            self.policy.record("write", path, decision, "policy")
            raise acp.RequestError(-32001, f"write denied by {self.policy.mode.value} mode: {path}")
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return schema.WriteTextFileResponse()

    async def create_terminal(self, *args: Any, **kwargs: Any) -> Any:
        raise acp.RequestError(-32001, "client terminals are not supported; deny and let the agent run its own tools")

    async def terminal_output(self, *args: Any, **kwargs: Any) -> Any:
        raise acp.RequestError(-32001, "no terminal")

    async def wait_for_terminal_exit(self, *args: Any, **kwargs: Any) -> Any:
        raise acp.RequestError(-32001, "no terminal")

    async def kill_terminal(self, *args: Any, **kwargs: Any) -> Any:
        raise acp.RequestError(-32001, "no terminal")

    async def release_terminal(self, *args: Any, **kwargs: Any) -> Any:
        raise acp.RequestError(-32001, "no terminal")

    async def mcp_message(self, *args: Any, **kwargs: Any) -> Any:
        raise acp.RequestError(-32001, "mcp is not bridged")

    async def create_elicitation(self, message: str, mode: Any, **kwargs: Any) -> Any:
        answer = await self.ask("question", message, [], tool_call={"mode": str(mode)})
        if answer in ("", "cancel"):  # 超时/取消的默认值也是 "cancel"，不能当答复
            return schema.CancelElicitationResponse()
        props = getattr(getattr(mode, "requested_schema", None), "properties", None)
        if not isinstance(props, dict):
            content = None  # url elicitation：用户只确认打开了链接
        elif len(props) == 1:
            content = {next(iter(props)): answer}
        else:
            # 一句话答复无法填多个表单字段；用通用键让 Agent 至少拿到原文
            content = {"text": answer}
        return schema.AcceptElicitationResponse(content=content)

    # -- adapter session API ------------------------------------------
    async def prompt(self, text: str, *, on_event: EventSink | None = None, timeout: float | None = None) -> TurnResult:
        if self._conn is None:
            raise RuntimeError("ACP session is not connected")
        self._text.clear()
        self._events.clear()
        self._on_event = on_event
        self._timed_out = False
        try:
            resp = await asyncio.wait_for(
                self._conn.prompt(self.session_id, [schema.TextContentBlock(text=text)]),
                timeout,
            )
            reason = resp.stop_reason
            usage = resp.usage.model_dump(exclude_none=True) if getattr(resp, "usage", None) else None
        except asyncio.TimeoutError:
            await self._conn.cancel(self.session_id)
            self._timed_out = True
            reason, usage = "timeout", None
        finally:
            self._on_event = None
        return TurnResult(
            text="".join(self._text).strip(),
            stop_reason=reason,
            events=list(self._events),
            session_id=self.session_id,
            interactions=list(self.interactions),
            timed_out=self._timed_out,
            usage=usage,
        )

    async def set_model(self, model: str) -> None:
        if self._conn is None:
            raise RuntimeError("session is not connected")
        try:
            resp = await self._conn.set_config_option("model", self.session_id, model)
        except Exception as exc:  # 模型名错误是最常见的部署问题，给出可选值
            available = ", ".join(m.id for m in self.models[:6]) or "（Agent 未返回模型列表）"
            raise ValueError(f"模型不可用: {model!r}（{exc}）。可选: {available} …") from exc
        if resp is not None:
            self._absorb(resp)

    async def set_mode(self, mode: str) -> None:
        if self._conn is None:
            raise RuntimeError("session is not connected")
        if self.modes and mode not in self.modes:
            raise ValueError(f"agent does not support mode {mode!r}; available: {self.modes}")
        await self._conn.set_session_mode(self.session_id, mode)

    async def cancel(self) -> None:
        if self._conn is not None:
            await self._conn.cancel(self.session_id)

    async def close(self) -> None:
        await self._stack.aclose()
        self._conn = None
        proc = self._proc
        if proc is not None and getattr(proc, "returncode", None) is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 5)
            except (ProcessLookupError, asyncio.TimeoutError):
                pass


def _permission_response(options: list[Any], answer: str) -> schema.RequestPermissionResponse:
    prefer = {
        "allow": ("allow_once", "allow_always"),
        "allow_once": ("allow_once",),
        "always": ("allow_always", "allow_once"),
        "allow_always": ("allow_always",),
        "deny": ("reject_once", "reject_always"),
        "reject_once": ("reject_once",),
    }.get(answer, ("reject_once", "reject_always"))
    for kind in prefer:
        for opt in options:
            if opt.kind == kind:
                return schema.RequestPermissionResponse(
                    outcome=schema.AllowedOutcome(option_id=opt.option_id)
                )
    return schema.RequestPermissionResponse(outcome=schema.DeniedOutcome())


class AcpAdapter(AgentAdapter):
    def __init__(
        self,
        command: tuple[str, ...] = ("opencode", "acp"),
        *,
        name: str = "opencode",
        title: str = "OpenCode",
        env: dict[str, str] | None = None,
    ) -> None:
        self.command = command
        self.name = name
        self.title = title
        self.env = env
        self._models: list[ModelInfo] = []

    async def probe(self) -> AgentInfo:
        binary = self.command[0]
        installed = shutil.which(binary) is not None or Path(binary).exists()
        info = AgentInfo(
            name=self.name,
            title=self.title,
            installed=installed,
            enforcement=compile_mode_table(self.name),
        )
        if not installed:
            info.notes.append(f"{binary} not found in PATH")
            return info
        probe_dir = Path(os.environ.get("AGENT_HUB_STATE_DIR", "/tmp")) / f"agent-hub-probe-{os.getpid()}"
        probe_dir.mkdir(parents=True, exist_ok=True)
        policy = PermissionPolicy(mode="plan", project_root=probe_dir)
        session = _AcpSession(self, str(probe_dir), policy)
        try:
            await session.start(model=None, mode=None, load=None)
            info.version = str(session.agent_info.get("version") or "") or None
            info.capabilities = session.capabilities
            self._models = session.models
            if session.capabilities.get("loadSession"):
                info.capabilities["loadSession"] = True
        except Exception as exc:  # noqa: BLE001 - probe must not crash startup
            info.installed = False
            info.notes.append(f"ACP handshake failed: {exc}")
        finally:
            await session.close()
        return info

    async def list_models(self, *, refresh: bool = False) -> list[ModelInfo]:
        if refresh or not self._models:
            await self.probe()
        return list(self._models)

    async def open(
        self,
        *,
        cwd: str,
        policy: PermissionPolicy,
        model: str | None = None,
        mode: str | None = None,
        session_id: str | None = None,
        env: dict[str, str] | None = None,
    ) -> AdapterSession:
        session = _AcpSession(self, cwd, policy, env=env)
        await session.start(model=model, mode=mode, load=session_id)
        self._models = session.models or self._models
        return session
