"""In-process fake adapter for tests and examples."""

from __future__ import annotations

import uuid
from typing import Any

from ..adapters.base import AdapterSession, AgentAdapter, EventSink
from ..models import AgentInfo, Event, ModelInfo, PermissionMode, TurnResult
from ..permissions import Enforcement, PermissionPolicy


class _FakeSession(AdapterSession):
    supports_hot_permission_switch = True

    def __init__(self, adapter: "FakeAdapter", cwd: str, policy: PermissionPolicy, session_id: str) -> None:
        super().__init__(policy)
        self.adapter = adapter
        self.cwd = cwd
        self.session_id = session_id
        self.history = adapter.histories.setdefault(session_id, [])

    async def prompt(self, text: str, *, on_event: EventSink | None = None, timeout: float | None = None) -> TurnResult:
        del timeout
        if text == "ASK_PERMISSION":
            answer = await self.ask(
                "permission",
                "write probe.txt?",
                ["allow_once", "reject_once"],
                tool_call={"tool": "write", "path": "probe.txt"},
            )
            out = f"permission:{answer}"
        elif text == "ASK_QUESTION":
            answer = await self.ask("question", "which env?", ["dev", "prod"])
            out = f"answer:{answer}"
        elif text == "BLOCK":
            if self.adapter.gate is not None:
                await self.adapter.gate.wait()
            out = "released"
        else:
            self.history.append(text)
            out = f"echo[{len(self.history)}]:{text}"
        event = Event("message", text=out)
        if on_event:
            on_event(event)
        return TurnResult(text=out, stop_reason="end_turn", events=[event], session_id=self.session_id)

    async def set_model(self, model: str) -> None:
        self.adapter.model = model

    async def set_mode(self, mode: str) -> None:
        self.adapter.mode = mode

    async def set_permission_mode(self, policy: PermissionPolicy) -> None:
        self.policy = policy

    async def cancel(self) -> None:
        return None

    async def close(self) -> None:
        return None


class FakeAdapter(AgentAdapter):
    name = "fake"
    title = "Fake ACP Agent"

    @property
    def enforcement(self) -> dict[str, Enforcement]:
        return {m.value: Enforcement.ENFORCED for m in PermissionMode}

    def __init__(self, models: tuple[str, ...] = ("test/model-a", "test/model-b")) -> None:
        self._models = [ModelInfo(id=m, name=m) for m in models]
        self.histories: dict[str, list[str]] = {}
        self.model: str | None = None
        self.mode: str | None = None
        self.closed: list[str] = []
        self.gate: Any = None  # optional asyncio.Event to hold a BLOCK turn

    async def probe(self) -> AgentInfo:
        return AgentInfo(
            name=self.name,
            title=self.title,
            installed=True,
            version="0",
            enforcement={m.value: Enforcement.ENFORCED for m in PermissionMode},
            capabilities={"loadSession": True},
        )

    async def list_models(self, *, refresh: bool = False) -> list[ModelInfo]:
        del refresh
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
        sid = session_id or uuid.uuid4().hex
        self.model = model or self.model
        self.mode = mode or self.mode
        return _FakeSession(self, cwd, policy, sid)
