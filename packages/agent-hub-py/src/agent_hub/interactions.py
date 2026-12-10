"""Cross-thread interaction broker: permissions and agent questions."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from .models import InteractionRequest

PERMISSION_TIMEOUT = 120.0


@dataclass(slots=True)
class InteractionAnswer:
    value: str
    timed_out: bool = False


@dataclass(slots=True)
class _Pending:
    request: InteractionRequest
    future: asyncio.Future[str]
    started: float = field(default_factory=time.monotonic)


class InteractionBroker:
    """Registers pending interactions and resolves them from any thread.

    ``wait`` is awaited inside the session loop; ``respond`` may be called from
    a web handler or CLI thread via ``loop.call_soon_threadsafe``.
    """

    def __init__(self, timeout: float = PERMISSION_TIMEOUT) -> None:
        self.timeout = timeout
        self._pending: dict[str, _Pending] = {}
        self._history: list[dict[str, Any]] = []

    def register(
        self,
        session_id: str,
        kind: str,
        question: str,
        *,
        options: list[str] | None = None,
        tool_call: dict[str, Any] | None = None,
        default: str | None = None,
    ) -> InteractionRequest:
        req = InteractionRequest(
            id=uuid.uuid4().hex[:12],
            kind=kind,
            session_id=session_id,
            question=question,
            options=options or [],
            tool_call=tool_call or {},
            default=default or ("deny" if kind == "permission" else "cancel"),
        )
        loop = asyncio.get_running_loop()
        self._pending[req.id] = _Pending(req, loop.create_future())
        return req

    async def wait(self, request: InteractionRequest, timeout: float | None = None) -> InteractionAnswer:
        pending = self._pending.get(request.id)
        if pending is None:
            return InteractionAnswer(request.default, timed_out=True)
        try:
            value = await asyncio.wait_for(asyncio.shield(pending.future), timeout or self.timeout)
            timed_out = False
        except asyncio.TimeoutError:
            value, timed_out = request.default, True
        finally:
            self._pending.pop(request.id, None)
        entry = {"id": request.id, "kind": request.kind, "value": value, "timed_out": timed_out}
        self._history.append(entry)
        request.to_dict()
        return InteractionAnswer(value, timed_out)

    def respond(self, interaction_id: str, value: str) -> bool:
        pending = self._pending.get(interaction_id)
        if pending is None or pending.future.done():
            return False
        pending.future.set_result(value)
        return True

    def respond_threadsafe(self, loop: asyncio.AbstractEventLoop, interaction_id: str, value: str) -> bool:
        loop.call_soon_threadsafe(self.respond, interaction_id, value)
        return interaction_id in self._pending

    def pending(self, session_id: str | None = None) -> list[dict[str, Any]]:
        return [
            p.request.to_dict()
            for p in self._pending.values()
            if session_id is None or p.request.session_id == session_id
        ]

    def history(self) -> list[dict[str, Any]]:
        return list(self._history)

    def withdraw_session(self, session_id: str) -> None:
        """Cancel pending interactions when a session closes."""
        for iid, p in list(self._pending.items()):
            if p.request.session_id == session_id:
                if not p.future.done():
                    p.future.set_result(p.request.default)
                self._pending.pop(iid, None)
