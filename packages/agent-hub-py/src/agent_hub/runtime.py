"""Session construction shared by the async API and SessionHost."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from .adapters import get_adapter
from .adapters.base import AgentAdapter
from .interactions import InteractionBroker
from .output_dir import allocate_output_dir
from .permissions import PermissionPolicy, audit_sink, roots_from
from .session import AgentSession, open_agent_session


def state_dir() -> Path:
    return Path(os.environ.get("AGENT_HUB_STATE_DIR", Path.home() / ".cache" / "agent_hub"))


async def create_session(
    agent: str | None = None,
    *,
    adapter: AgentAdapter | None = None,
    cwd: str,
    permission_mode: str = "build",
    model: str | None = None,
    mode: str | None = None,
    output_root: str | None = None,
    output_dir: str | None = None,
    output_name: str | None = None,
    requirement_title: str = "",
    read_roots: list[str] | tuple[str, ...] = (),
    broker: InteractionBroker | None = None,
    transcript_dir: str | None = None,
    handoff_from: str | None = None,
    env: dict[str, str] | None = None,
    confirm_writes: bool | None = None,
) -> AgentSession:
    adapter = adapter or get_adapter(agent or "opencode")
    cwd = str(Path(cwd).expanduser().resolve())

    level = adapter.enforcement.get(str(permission_mode))
    if level is not None and getattr(level, "value", level) == "unsupported":
        raise ValueError(
            f"{adapter.name} 无法强制权限模式 {permission_mode!r}；"
            "请换用支持该隔离的 Agent（opencode 四态全支持），或选该 Agent 能强制的模式"
        )

    if output_dir is None and (output_root is not None or requirement_title):
        root = output_root or "output"
        root_path = Path(root).expanduser()
        if not root_path.is_absolute():
            root_path = Path(cwd) / root_path  # 相对输出根按项目目录解析，不随进程 cwd 漂移
        output_dir = str(allocate_output_dir(root_path, requirement_title or "requirement", name=output_name))

    base = Path(transcript_dir) if transcript_dir else state_dir()
    transcript = base / "transcripts" / f"{adapter.name}-{uuid.uuid4().hex[:12]}.jsonl"

    if confirm_writes is None:
        confirm_writes = os.getenv("AGENT_CONFIRM_WRITES", "0").strip().lower() not in (
            "0", "false", "no", "off",
        )

    policy = PermissionPolicy(
        mode=permission_mode,  # type: ignore[arg-type]
        project_root=cwd,
        read_roots=roots_from(read_roots),
        write_roots=[output_dir] if output_dir else [],
        confirm_writes=confirm_writes,
        confirm_exec=confirm_writes,
        audit=audit_sink(base / "audit.jsonl"),
    )
    broker = broker or InteractionBroker()

    return await open_agent_session(
        adapter,
        cwd=cwd,
        policy=policy,
        broker=broker,
        model=model,
        mode=mode,
        output_dir=output_dir,
        transcript_path=str(transcript),
        handoff_from=handoff_from,
        env=env,
    )


async def attach_session(
    ref: object,
    *,
    adapter: AgentAdapter,
    cwd: str,
    permission_mode: str,
    output_dir: str | None,
    read_roots: list[str] | tuple[str, ...] = (),
    broker: InteractionBroker | None = None,
    env: dict[str, str] | None = None,
    confirm_writes: bool | None = None,
) -> AgentSession:
    """Re-attach to an existing agent session (session/load or --session-id)."""
    ref_dict = ref.to_dict() if hasattr(ref, "to_dict") else dict(ref)  # type: ignore[arg-type]
    base = state_dir()
    if confirm_writes is None:
        confirm_writes = os.getenv("AGENT_CONFIRM_WRITES", "0").strip().lower() not in (
            "0", "false", "no", "off",
        )
    policy = PermissionPolicy(
        mode=permission_mode,  # type: ignore[arg-type]
        project_root=cwd,
        read_roots=roots_from(read_roots),
        write_roots=[output_dir] if output_dir else [],
        confirm_writes=confirm_writes,
        confirm_exec=confirm_writes,
        audit=audit_sink(base / "audit.jsonl"),
    )
    return await open_agent_session(
        adapter,
        cwd=cwd,
        policy=policy,
        broker=broker or InteractionBroker(),
        model=ref_dict.get("model"),
        mode=ref_dict.get("mode"),
        output_dir=output_dir,
        transcript_path=ref_dict.get("transcript_path"),
        handoff_from=ref_dict.get("handoff_from"),
        session_id=ref_dict.get("session_id"),
        env=env,
    )
