"""Process-wide session host: one loop thread owns every live agent session.

Sync nodes (DevFlow) submit turns from worker threads; the agent process and its
asyncio loop stay alive across turns instead of being closed by ``asyncio.run``.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from .interactions import InteractionBroker
from .models import Event, SessionRef, TurnResult
from .runtime import create_session
from .session import AgentSession


class SessionHost:
    def __init__(self, *, interaction_timeout: float = 120.0) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_forever, name="agent-hub", daemon=True)
        self._sessions: dict[str, AgentSession] = {}
        self._lock = threading.Lock()
        self._broker = InteractionBroker(interaction_timeout)
        self._thread.start()

    def _run_forever(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    # -- loop plumbing -------------------------------------------------
    def submit(self, coro: Any, timeout: float | None = None) -> Any:
        future: Future[Any] = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout)

    def submit_async(self, coro: Any) -> Future[Any]:
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def shutdown(self) -> None:
        async def _close_all() -> None:
            for session in list(self._sessions.values()):
                await session.close()
            self._sessions.clear()

        try:
            self.submit(_close_all(), timeout=30)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5)

    # -- session API ---------------------------------------------------
    def open_session(
        self,
        agent: str,
        cwd: str,
        *,
        permission_mode: str = "build",
        model: str | None = None,
        mode: str | None = None,
        output_root: str | None = None,
        output_dir: str | None = None,
        output_name: str | None = None,
        requirement_title: str = "",
        read_roots: list[str] | tuple[str, ...] = (),
        adapter: Any = None,
        timeout: float | None = 300,
        confirm_writes: bool | None = None,
    ) -> SessionRef:
        session = self.submit(
            create_session(
                agent,
                adapter=adapter,
                cwd=cwd,
                permission_mode=permission_mode,
                model=model,
                mode=mode,
                output_root=output_root,
                output_dir=output_dir,
                output_name=output_name,
                requirement_title=requirement_title,
                read_roots=read_roots,
                broker=self._broker,
                confirm_writes=confirm_writes,
            ),
            timeout=timeout,
        )
        self._register(session)
        return session.ref

    def resume_session(
        self,
        ref: SessionRef,
        *,
        adapter: Any = None,
        read_roots: list[str] | tuple[str, ...] = (),
        timeout: float | None = 120,
        confirm_writes: bool | None = None,
    ) -> SessionRef:
        from .adapters import get_adapter
        from .runtime import attach_session

        session = self.submit(
            attach_session(
                ref,
                adapter=adapter or get_adapter(ref.agent),
                cwd=ref.cwd,
                permission_mode=ref.permission_mode,
                output_dir=ref.output_dir,
                read_roots=read_roots,
                broker=self._broker,
                confirm_writes=confirm_writes,
            ),
            timeout=timeout,
        )
        self._register(session)
        if session.ref.session_id != ref.session_id:
            ref.session_id = session.ref.session_id
        return session.ref

    def turn(
        self,
        ref: SessionRef,
        prompt: str,
        *,
        on_event: Callable[[Event], None] | None = None,
        timeout: float | None = None,
        submit_timeout: float | None = None,
    ) -> TurnResult:
        session = self._get(ref)
        return self.submit(session.turn(prompt, on_event=on_event, timeout=timeout), timeout=submit_timeout)

    def respond(self, ref: SessionRef, interaction_id: str, value: str) -> bool:
        session = self._get(ref)
        return bool(self.submit(_respond(session, interaction_id, value), timeout=10))

    def set_model(self, ref: SessionRef, model: str) -> None:
        session = self._get(ref)
        self.submit(session.set_model(model), timeout=60)

    def set_mode(self, ref: SessionRef, mode: str) -> None:
        session = self._get(ref)
        self.submit(session.set_mode(mode), timeout=60)

    def set_permission_mode(self, ref: SessionRef, mode: str) -> None:
        session = self._get(ref)
        self.submit(session.set_permission_mode(mode), timeout=60)

    def pending_interactions(self, ref: SessionRef) -> list[dict[str, Any]]:
        session = self._get(ref)
        reply: list[dict[str, Any]] = self.submit(_pending(session), timeout=10)
        return reply

    def close_session(self, ref: SessionRef) -> None:
        session = self._sessions.pop(ref.session_id, None)
        if session is not None:
            self.submit(session.close(), timeout=60)

    def broker(self) -> InteractionBroker:
        return self._broker

    # -- internals -----------------------------------------------------
    def _register(self, session: AgentSession) -> None:
        with self._lock:
            self._sessions[session.ref.session_id] = session

    def is_live(self, session_id: str) -> bool:
        return session_id in self._sessions

    def _get(self, ref: SessionRef) -> AgentSession:
        session = self._sessions.get(ref.session_id)
        if session is None:
            raise KeyError(f"session {ref.session_id!r} is not live; resume it first")
        return session


async def _respond(session: AgentSession, interaction_id: str, value: str) -> bool:
    return session.respond(interaction_id, value)


async def _pending(session: AgentSession) -> list[dict[str, Any]]:
    return session.pending_interactions()
