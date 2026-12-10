"""Session state machine, transcript and turn handling."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from .adapters.base import AdapterSession, AgentAdapter, EventSink
from .interactions import InteractionBroker
from .models import Event, SessionRef, SessionState, TurnResult
from .permissions import PermissionPolicy


class SessionBusyError(RuntimeError):
    pass


class SessionClosedError(RuntimeError):
    pass


class AgentSession:
    """One thread-bound agent conversation. Turns are strictly serialized."""

    def __init__(
        self,
        ref: SessionRef,
        adapter_session: AdapterSession,
        policy: PermissionPolicy,
        broker: InteractionBroker,
    ) -> None:
        self.ref = ref
        self.adapter_session = adapter_session
        self.policy = policy
        self.broker = broker
        self.state = SessionState.CREATED
        self._turn_lock = asyncio.Lock()
        self._turn_index = 0
        self._closed = False
        self._transcript = Path(ref.transcript_path) if ref.transcript_path else None
        if self._transcript:
            self._transcript.parent.mkdir(parents=True, exist_ok=True)
        self.adapter_session.set_ask(self._ask)

    # -- interaction bridge -------------------------------------------
    async def _ask(self, kind: str, question: str, options: list[str], **extra: Any) -> str:
        if self._closed:
            return "deny" if kind == "permission" else ""
        request = self.broker.register(
            self.ref.session_id,
            kind,
            question,
            options=options,
            tool_call=extra.get("tool_call"),
        )
        self.state = SessionState.WAITING_INPUT
        self._log({"type": "interaction", **request.to_dict()})
        try:
            answer = await self.broker.wait(request)
        finally:
            self.state = SessionState.ACTIVE
        if answer.timed_out:
            self._log({"type": "interaction_timeout", "id": request.id, "kind": kind})
        return answer.value

    def respond(self, interaction_id: str, value: str) -> bool:
        return self.broker.respond(interaction_id, value)

    def pending_interactions(self) -> list[dict[str, Any]]:
        return self.broker.pending(self.ref.session_id)

    # -- turns ---------------------------------------------------------
    async def turn(
        self,
        prompt: str,
        *,
        on_event: EventSink | None = None,
        timeout: float | None = None,
    ) -> TurnResult:
        if self._closed:
            raise SessionClosedError("session is closed")
        if self._turn_lock.locked():
            raise SessionBusyError("a turn is already running on this session")
        async with self._turn_lock:
            self._turn_index += 1
            self.state = SessionState.ACTIVE
            self._log({"type": "turn_start", "turn": self._turn_index, "prompt": prompt})
            sink = self._event_sink(on_event)
            try:
                result = await self.adapter_session.prompt(prompt, on_event=sink, timeout=timeout)
            finally:
                if self.state is not SessionState.CLOSED:
                    self.state = SessionState.ACTIVE
            result.session_id = result.session_id or self.ref.session_id
            self._log({"type": "turn_end", "turn": self._turn_index, "result": result.to_dict()})
            return result

    def _event_sink(self, on_event: EventSink | None) -> EventSink:
        def _sink(event: Event) -> None:
            self._log({"type": "event", "turn": self._turn_index, **event.to_dict()})
            if on_event:
                on_event(event)

        return _sink

    # -- settings ------------------------------------------------------
    async def set_model(self, model: str) -> None:
        await self.adapter_session.set_model(model)
        self.ref.model = model

    async def set_mode(self, mode: str) -> None:
        await self.adapter_session.set_mode(mode)
        self.ref.mode = mode

    async def set_permission_mode(self, mode: str) -> None:
        policy = PermissionPolicy(
            mode=mode,  # type: ignore[arg-type]
            project_root=self.policy.project_root,
            read_roots=self.policy.read_roots,
            write_roots=self.policy.write_roots,
            confirm_writes=self.policy.confirm_writes,
            confirm_exec=self.policy.confirm_exec,
            audit=self.policy.audit,
        )
        await self.adapter_session.set_permission_mode(policy)
        self.policy = policy
        self.ref.permission_mode = policy.mode.value

    async def cancel(self) -> None:
        await self.adapter_session.cancel()
        self.state = SessionState.ACTIVE

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.state = SessionState.CLOSED
        self.broker.withdraw_session(self.ref.session_id)
        await self.adapter_session.close()
        self._log({"type": "closed"})

    # -- transcript ----------------------------------------------------
    def _log(self, entry: dict[str, Any]) -> None:
        if not self._transcript:
            return
        with open(self._transcript, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")

    def read_transcript(self) -> list[dict[str, Any]]:
        if not self._transcript or not self._transcript.exists():
            return []
        out = []
        for line in self._transcript.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out


async def open_agent_session(
    adapter: AgentAdapter,
    *,
    cwd: str,
    policy: PermissionPolicy,
    broker: InteractionBroker,
    model: str | None = None,
    mode: str | None = None,
    output_dir: str | None = None,
    transcript_path: str | None = None,
    handoff_from: str | None = None,
    session_id: str | None = None,
    env: dict[str, str] | None = None,
) -> AgentSession:
    cwd = str(Path(cwd).expanduser().resolve())
    adapter_session = await adapter.open(
        cwd=cwd,
        policy=policy,
        model=model,
        mode=mode,
        session_id=session_id,
        env=env,
    )
    ref = SessionRef(
        agent=adapter.name,
        session_id=adapter_session.session_id,
        cwd=cwd,
        permission_mode=policy.mode.value,
        model=model,
        mode=mode,
        output_dir=output_dir,
        transcript_path=transcript_path,
        handoff_from=handoff_from,
    )
    if not transcript_path:
        base = Path(os.environ.get("AGENT_HUB_STATE_DIR", Path.home() / ".cache" / "agent_hub"))
        transcript = base / "transcripts" / f"{adapter.name}-{ref.session_id}.jsonl"
        ref.transcript_path = str(transcript)
    session = AgentSession(ref, adapter_session, policy, broker)
    await _apply_settings(session, model=model, mode=mode)
    session.state = SessionState.ACTIVE
    return session


async def _apply_settings(session: AgentSession, *, model: str | None, mode: str | None) -> None:
    if model:
        await session.adapter_session.set_model(model)
    if mode:
        await session.adapter_session.set_mode(mode)
