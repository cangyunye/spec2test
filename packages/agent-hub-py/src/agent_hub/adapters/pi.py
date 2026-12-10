"""Pi adapter: one process per turn, session continuity via ``--session-id``.

Pi has no ACP surface (verified: RPC mode is documented JSONL, but it exposes no
permission/approval command), so permissions are advisory (tool allowlists) and
interactions are not supported. This is declared, not hidden.

Output contract (verified against pi 1.9.0 ``--print --mode json``): JSONL events
with ``message_start/message_end/message_update/turn_end/agent_end/agent_settled``.
The assistant reply is ``turn_end.message.content``; a failed provider call still
exits 0 and only shows up as ``stopReason == "error"`` + ``errorMessage``.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from typing import Any

from ..models import AgentInfo, Event, ModelInfo, TurnResult
from ..permissions import PermissionPolicy, compile_mode_table
from .base import AdapterSession, AgentAdapter, EventSink


class PiError(RuntimeError):
    """Provider/model/CLI failure surfaced from pi's JSON event stream."""


def _parts_text(content: Any) -> str:
    """Assistant ``content`` is a list of parts ({"type":"text","text":...})."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    chunks = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
            chunks.append(part["text"])
        elif isinstance(part, str):
            chunks.append(part)
    return "".join(chunks)


def parse_events(raw: str) -> tuple[str, str, str | None, list[Event]]:
    """JSONL stream → (assistant text, stop reason, error message, events).

    Only the last assistant ``turn_end``/``message_end`` is used: ``agent_end``
    repeats the whole run, so concatenating everything would duplicate output.
    """
    text, stop_reason, error = "", "end_turn", None
    events: list[Event] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            text = (text + "\n" + line).strip() if text else line  # --mode text 或日志行
            continue
        if not isinstance(obj, dict):
            continue
        kind = obj.get("type")
        if kind == "message_update":
            # 增量 delta 会在最终 turn_end 里重放一遍，不单独记事件以免重复内容
            continue
        if kind not in ("turn_end", "message_end"):
            continue
        msg = obj.get("message") or {}
        if msg.get("role") != "assistant":
            continue
        reply = _parts_text(msg.get("content"))
        if reply or kind == "turn_end":
            text = reply or text
        reason = msg.get("stopReason")
        if reason:
            stop_reason = {
                "end_turn": "end_turn",
                "stop": "end_turn",
                "error": "error",
                "aborted": "cancelled",
                "max_tokens": "max_tokens",
            }.get(str(reason), str(reason))
        if msg.get("errorMessage"):
            error = str(msg["errorMessage"])
    if stop_reason == "error" and not error:
        error = "pi reported stopReason=error without an error message"
    return text.strip(), stop_reason, error, events


def parse_model_table(raw: str) -> list[ModelInfo]:
    """``pi --list-models`` is a fixed-width table: provider, model, context…"""
    models: list[ModelInfo] = []
    for line in raw.splitlines():
        cols = line.split()
        if len(cols) < 2 or cols[0] in ("provider", "─", "-") or line.lstrip().startswith(("provider", "-")):
            continue
        provider, model = cols[0], cols[1]
        if not provider.replace("-", "").replace("_", "").isalnum():
            continue
        models.append(ModelInfo(id=f"{provider}/{model}", name=f"{provider}/{model}",
                                description=" ".join(cols[2:]) or None))
    return models


class _PiSession(AdapterSession):
    supports_hot_permission_switch = False

    def __init__(self, adapter: "PiAdapter", cwd: str, policy: PermissionPolicy) -> None:
        super().__init__(policy)
        self.adapter = adapter
        self.cwd = cwd
        self.session_id = uuid.uuid4().hex
        self.model: str | None = None
        self.mode: str | None = None

    def _args(self, prompt: str) -> list[str]:
        args = ["--print", "--mode", "json", "--session-id", self.session_id]
        if self.model:
            # pi 的模型 id 是 provider/model，但 --model 接受模糊匹配：
            # 只传 "deepseek/deepseek-flash" 会命中 openrouter 的同名模型并报 ambiguous，
            # 必须拆成 --provider + --model（实测 pi 1.9.0）。
            if "/" in self.model:
                provider, _, model = self.model.partition("/")
                args += ["--provider", provider, "--model", model]
            else:
                args += ["--model", self.model]
        args += self.policy.pi_tools()
        args += ["--", prompt]
        return args

    async def prompt(self, text: str, *, on_event: EventSink | None = None, timeout: float | None = None) -> TurnResult:
        proc = await asyncio.create_subprocess_exec(
            self.adapter.binary,
            *self._args(text),
            cwd=self.cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return TurnResult(text="", stop_reason="timeout", session_id=self.session_id, timed_out=True)

        raw = out.decode("utf-8", errors="replace")
        reply, stop_reason, error, events = parse_events(raw)
        if stop_reason == "error":
            # exit code 仍是 0：只在事件流里报错，必须显式上抛
            raise PiError(f"pi 调用失败: {error}")
        if proc.returncode != 0 and not reply:
            raise PiError(f"pi exited {proc.returncode}: {err.decode('utf-8', errors='replace')[:400]}")
        events.append(Event("message", text=reply))
        if on_event:
            for event in events:
                on_event(event)
        return TurnResult(
            text=reply,
            stop_reason=stop_reason,
            events=events,
            session_id=self.session_id,
        )

    async def set_model(self, model: str) -> None:
        self.model = model

    async def set_mode(self, mode: str) -> None:
        self.mode = mode

    async def cancel(self) -> None:
        return None

    async def close(self) -> None:
        return None


class PiAdapter(AgentAdapter):
    def __init__(self, binary: str = "pi") -> None:
        self.binary = binary
        self.name = "pi"
        self.title = "Pi"
        self._models: list[ModelInfo] = []

    async def probe(self) -> AgentInfo:
        installed = shutil.which(self.binary) is not None
        info = AgentInfo(
            name=self.name,
            title=self.title,
            installed=installed,
            enforcement=compile_mode_table(self.name),
            capabilities={"interactive": False, "acp": False, "rpc": True},
            notes=[
                "无原生权限请求：模式只能编译成工具白名单（advisory）",
                "`pi auth check` 只校验凭据存在，不校验有效期；真实可用性需一次试跑",
            ],
        )
        if not installed:
            info.notes.append("pi not found in PATH")
            return info
        try:
            proc = await asyncio.create_subprocess_exec(
                self.binary, "--version", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
            )
            out, _ = await asyncio.wait_for(proc.communicate(), 20)
            info.version = out.decode().strip().splitlines()[0] if out.strip() else None
        except Exception as exc:  # noqa: BLE001
            info.notes.append(f"version check failed: {exc}")
        return info

    async def list_models(self, *, refresh: bool = False) -> list[ModelInfo]:
        if self._models and not refresh:
            return list(self._models)
        proc = await asyncio.create_subprocess_exec(
            self.binary, "--list-models", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 60)
        self._models = parse_model_table(out.decode("utf-8", errors="replace"))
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
        del env
        session = _PiSession(self, cwd, policy)
        if session_id:
            session.session_id = session_id
        session.model = model
        session.mode = mode
        return session
