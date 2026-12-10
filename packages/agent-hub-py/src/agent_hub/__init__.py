"""agent_hub: ACP-first long-session agent scheduling.

One flow thread == one agent session. Sync API uses a process-wide
:class:`SessionHost`; async callers use the ``a*`` variants in the same loop.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from .adapters import get_adapter, known_agents
from .adapters.base import AgentAdapter
from .handoff import handoff_context
from .host import SessionHost
from .models import (
    AgentInfo,
    Enforcement,
    Event,
    InteractionRequest,
    ModelInfo,
    PermissionMode,
    SessionRef,
    SessionState,
    TurnResult,
    utc_now,
)
from .output_dir import allocate_output_dir, sanitize_name
from .permissions import Decision, PermissionPolicy, compile_mode_table, is_within
from .runtime import create_session
from .session import AgentSession, SessionBusyError, SessionClosedError

__version__ = "0.1.0"

_default_host: SessionHost | None = None
_host_lock = threading.Lock()


def get_host() -> SessionHost:
    global _default_host
    with _host_lock:
        if _default_host is None:
            _default_host = SessionHost()
        return _default_host


# -- sync API ---------------------------------------------------------
def open_session(
    agent: str = "opencode",
    cwd: str = ".",
    *,
    permission_mode: str = "build",
    model: str | None = None,
    mode: str | None = None,
    output_root: str | None = None,
    output_dir: str | None = None,
    output_name: str | None = None,
    requirement_title: str = "",
    read_roots: list[str] | tuple[str, ...] = (),
    adapter: AgentAdapter | None = None,
    timeout: float | None = 300,
    confirm_writes: bool | None = None,
) -> SessionRef:
    return get_host().open_session(
        agent,
        cwd,
        permission_mode=permission_mode,
        model=model,
        mode=mode,
        output_root=output_root,
        output_dir=output_dir,
        output_name=output_name,
        requirement_title=requirement_title,
        read_roots=read_roots,
        adapter=adapter,
        timeout=timeout,
        confirm_writes=confirm_writes,
    )


def resume_session(
    ref: SessionRef,
    *,
    adapter: AgentAdapter | None = None,
    read_roots: list[str] | tuple[str, ...] = (),
    timeout: float | None = 120,
) -> SessionRef:
    return get_host().resume_session(ref, adapter=adapter, read_roots=read_roots, timeout=timeout)


def turn(
    ref: SessionRef,
    prompt: str,
    *,
    on_event: Callable[[Event], None] | None = None,
    timeout: float | None = None,
) -> TurnResult:
    return get_host().turn(ref, prompt, on_event=on_event, timeout=timeout)


def respond(ref: SessionRef, interaction_id: str, value: str) -> bool:
    return get_host().respond(ref, interaction_id, value)


def pending_interactions(ref: SessionRef) -> list[dict[str, Any]]:
    return get_host().pending_interactions(ref)


def close_session(ref: SessionRef) -> None:
    get_host().close_session(ref)


def list_models(agent: str, *, refresh: bool = False) -> list[ModelInfo]:
    return get_host().submit(get_adapter(agent).list_models(refresh=refresh), timeout=120)


def probe_agents(agents: list[str] | None = None) -> list[AgentInfo]:
    names = agents or ["opencode", "pi"]

    async def _probe() -> list[AgentInfo]:
        import asyncio

        return list(await asyncio.gather(*(get_adapter(n).probe() for n in names)))

    return get_host().submit(_probe(), timeout=180)


# -- async API --------------------------------------------------------
async def aopen_session(
    agent: str = "opencode",
    cwd: str = ".",
    *,
    permission_mode: str = "build",
    model: str | None = None,
    mode: str | None = None,
    output_root: str | None = None,
    output_dir: str | None = None,
    output_name: str | None = None,
    requirement_title: str = "",
    read_roots: list[str] | tuple[str, ...] = (),
    adapter: AgentAdapter | None = None,
    broker: Any = None,
) -> AgentSession:
    return await create_session(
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
        broker=broker,
    )


async def aturn(
    session: AgentSession,
    prompt: str,
    *,
    on_event: Callable[[Event], None] | None = None,
    timeout: float | None = None,
) -> TurnResult:
    return await session.turn(prompt, on_event=on_event, timeout=timeout)


async def aclose_session(session: AgentSession) -> None:
    await session.close()


__all__ = [
    "AgentInfo",
    "AgentAdapter",
    "AgentSession",
    "Decision",
    "Enforcement",
    "Event",
    "InteractionRequest",
    "ModelInfo",
    "PermissionMode",
    "PermissionPolicy",
    "SessionBusyError",
    "SessionClosedError",
    "SessionHost",
    "SessionRef",
    "SessionState",
    "TurnResult",
    "__version__",
    "aclose_session",
    "allocate_output_dir",
    "aopen_session",
    "aturn",
    "close_session",
    "compile_mode_table",
    "get_adapter",
    "get_host",
    "handoff_context",
    "is_within",
    "known_agents",
    "list_models",
    "open_session",
    "pending_interactions",
    "probe_agents",
    "respond",
    "resume_session",
    "sanitize_name",
    "turn",
    "utc_now",
]
