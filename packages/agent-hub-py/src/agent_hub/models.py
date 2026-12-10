"""Public data model for agent_hub."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PermissionMode(str, Enum):
    PLAN = "plan"
    SCOPE = "scope"
    BUILD = "build"
    AUTO = "auto"


class Enforcement(str, Enum):
    """How strongly an adapter can enforce a permission mode."""

    ENFORCED = "enforced"  # agent itself refuses
    ADVISORY = "advisory"  # only client callbacks / tool allowlists
    UNSUPPORTED = "unsupported"


class SessionState(str, Enum):
    CREATED = "created"
    ACTIVE = "active"
    WAITING_INPUT = "waiting_input"
    DETACHED = "detached"
    CLOSED = "closed"


@dataclass(slots=True)
class ModelInfo:
    id: str
    name: str
    description: str | None = None


@dataclass(slots=True)
class AgentInfo:
    name: str
    title: str
    installed: bool
    version: str | None = None
    auth: str | None = None
    capabilities: dict[str, Any] = field(default_factory=dict)
    enforcement: dict[str, Enforcement] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.installed


@dataclass(slots=True)
class SessionRef:
    """Serializable handle to one agent session."""

    agent: str
    session_id: str
    cwd: str
    permission_mode: str = PermissionMode.BUILD.value
    model: str | None = None
    mode: str | None = None
    output_dir: str | None = None
    transcript_path: str | None = None
    handoff_from: str | None = None
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "session_id": self.session_id,
            "cwd": self.cwd,
            "permission_mode": self.permission_mode,
            "model": self.model,
            "mode": self.mode,
            "output_dir": self.output_dir,
            "transcript_path": self.transcript_path,
            "handoff_from": self.handoff_from,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionRef":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass(slots=True)
class Event:
    """Normalized stream/turn event. Unknown agent events become kind='meta'."""

    kind: str  # message | thought | tool_call | meta | user_message | permission
    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "text": self.text, "data": self.data, "at": self.at}


@dataclass(slots=True)
class TurnResult:
    text: str
    stop_reason: str
    events: list[Event] = field(default_factory=list)
    session_id: str = ""
    interactions: list[dict[str, Any]] = field(default_factory=list)
    timed_out: bool = False
    usage: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "stop_reason": self.stop_reason,
            "events": [e.to_dict() for e in self.events],
            "session_id": self.session_id,
            "interactions": self.interactions,
            "timed_out": self.timed_out,
            "usage": self.usage,
        }


@dataclass(slots=True)
class InteractionRequest:
    """A pending permission request or agent question."""

    id: str
    kind: str  # permission | question
    session_id: str
    question: str
    options: list[str] = field(default_factory=list)
    tool_call: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now)
    default: str = "deny"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "session_id": self.session_id,
            "question": self.question,
            "options": self.options,
            "tool_call": self.tool_call,
            "created_at": self.created_at,
            "default": self.default,
        }
