"""Permission modes and per-agent compilation.

ACP only carries permission *requests* (agent -> client) and client-side
fs/terminal callbacks; it defines no policy and cannot force an agent to ask.
The library therefore owns a project-level mode set and each adapter compiles
it into whatever the agent can actually enforce.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import Enforcement, PermissionMode

PI_READ_ONLY_TOOLS = "read,glob,grep,list"

READ_ACTIONS = {"read", "list", "glob", "grep", "search"}
WRITE_ACTIONS = {"edit", "write", "create", "delete", "move", "rename"}
EXEC_ACTIONS = {"execute", "exec", "bash", "shell", "terminal", "run"}
NETWORK_ACTIONS = {"fetch", "webfetch", "network", "http"}

# ACP tool kinds -> policy actions
_ACP_KIND = {
    "read": "read",
    "search": "read",
    "edit": "write",
    "delete": "write",
    "move": "write",
    "execute": "execute",
    "fetch": "fetch",
    "think": "read",
    "switch_mode": "read",
    "other": "other",
}


def real_path(value: str | os.PathLike[str]) -> Path:
    return Path(os.path.realpath(os.path.expanduser(str(value))))


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """True if the *real* path is inside the real root (symlink-safe)."""
    p, r = str(real_path(path)), str(real_path(root))
    try:
        return os.path.commonpath([p, r]) == r
    except ValueError:  # different drives on Windows
        return False


@dataclass(slots=True)
class Decision:
    allowed: bool | None  # None means "ask the user"
    rule: str
    reason: str = ""


@dataclass(slots=True)
class PermissionPolicy:
    mode: PermissionMode
    project_root: str | os.PathLike[str]
    read_roots: list[str] = field(default_factory=list)
    write_roots: list[str] = field(default_factory=list)
    confirm_writes: bool = True  # build mode only
    confirm_exec: bool = True  # build mode only
    allowed_hosts: list[str] = field(default_factory=list)  # empty = no network except auto
    audit: Callable[[dict[str, Any]], None] | None = None

    def __post_init__(self) -> None:
        self.mode = PermissionMode(self.mode)
        self.project_root = str(real_path(self.project_root))
        self.read_roots = [str(real_path(p)) for p in self.read_roots]
        self.write_roots = [str(real_path(p)) for p in self.write_roots]

    # -- path helpers -------------------------------------------------
    def _in_write_root(self, path: str | None) -> bool:
        return bool(path) and any(is_within(path, r) for r in self.write_roots)

    def _in_read_root(self, path: str | None) -> bool:
        return bool(path) and (
            any(is_within(path, r) for r in self.read_roots) or self._in_write_root(path)
        )

    # -- decision -----------------------------------------------------
    def decide(self, action: str, resource: str | None = None) -> Decision:
        mode = self.mode
        if mode is PermissionMode.AUTO:
            return Decision(True, "auto")

        if mode is PermissionMode.PLAN:
            if action in WRITE_ACTIONS:
                return Decision(False, "plan:no-write")
            if action in EXEC_ACTIONS:
                return Decision(False, "plan:no-exec")
            if action in NETWORK_ACTIONS:
                return Decision(False, "plan:no-network")
            return Decision(True, "plan:read-only")

        if mode is PermissionMode.SCOPE:
            if action in NETWORK_ACTIONS:
                return Decision(False, "scope:no-network")
            if action in EXEC_ACTIONS:
                return Decision(False, "scope:no-exec")
            if action in WRITE_ACTIONS:
                return (
                    Decision(True, "scope:write-root")
                    if self._in_write_root(resource)
                    else Decision(False, "scope:outside-write-root", str(resource or ""))
                )
            if action in READ_ACTIONS:
                return (
                    Decision(True, "scope:read-root")
                    if self._in_read_root(resource)
                    else Decision(False, "scope:outside-read-root", str(resource or ""))
                )
            return Decision(False, "scope:unknown-action")

        # build
        if action in WRITE_ACTIONS:
            if resource and not is_within(resource, self.project_root):
                return Decision(False, "build:outside-project", str(resource))
            return Decision(None if self.confirm_writes else True, "build:write")
        if action in EXEC_ACTIONS:
            return Decision(None if self.confirm_exec else True, "build:exec")
        if action in NETWORK_ACTIONS:
            return Decision(None, "build:network")
        return Decision(True, "build:read")

    def record(self, action: str, resource: str | None, decision: Decision, source: str) -> None:
        entry = {
            "mode": self.mode.value,
            "action": action,
            "resource": resource,
            "result": "allow" if decision.allowed else ("ask" if decision.allowed is None else "deny"),
            "rule": decision.rule,
            "source": source,
        }
        if self.audit:
            self.audit(entry)

    # -- compilation --------------------------------------------------
    def opencode_config(self) -> dict[str, Any]:
        """Config content for OPENCODE_CONFIG_CONTENT."""
        edit_rule: Any
        if self.write_roots:
            edit_rule = {"*": "deny"}
            edit_rule.update({f"{r}/**": "allow" for r in self.write_roots})
        else:
            edit_rule = "deny"

        if self.mode is PermissionMode.PLAN:
            return {
                "permission": {
                    "edit": "deny",
                    "bash": "deny",
                    "webfetch": "deny",
                    "external_directory": "deny",
                }
            }
        if self.mode is PermissionMode.SCOPE:
            return {
                "permission": {
                    "edit": edit_rule,
                    "bash": "deny",
                    "webfetch": "deny",
                    "external_directory": "deny",
                }
            }
        if self.mode is PermissionMode.AUTO:
            return {"permission": {"*": "allow"}}
        # build
        return {
            "permission": {
                "edit": "ask" if self.confirm_writes else "allow",
                "bash": "ask" if self.confirm_exec else "allow",
                "webfetch": "ask",
                "external_directory": "ask",
            }
        }

    def pi_tools(self) -> list[str]:
        """Pi 的工具控制参数。

        实测 pi 1.9.0：`--exclude-tools write,edit,bash` **拦不住**——主 agent 会用
        `subagent` 工具把活派给带默认工具的子 agent，文件照样被写。只有 `--tools`
        白名单（裸名 = allowlist，会连 subagent 一起去掉）能真正收窄能力。
        `scope` 想限制「只能写产出目录」在 Pi 上做不到（无路径参数），如实降级。
        """
        if self.mode is PermissionMode.PLAN:
            return ["--tools", PI_READ_ONLY_TOOLS]
        if self.mode is PermissionMode.SCOPE:
            # 能写但无法限定目录 → 仍 advisory；至少不带 bash/subagent
            return ["--tools", f"{PI_READ_ONLY_TOOLS},write,edit"]
        return []

    @staticmethod
    def action_from_acp_kind(kind: str | None) -> str:
        return _ACP_KIND.get(kind or "other", "other")


def compile_mode_table(adapter: str) -> dict[str, Enforcement]:
    """Static enforcement matrix per adapter family."""
    if adapter == "opencode":
        return {
            "plan": Enforcement.ENFORCED,
            "scope": Enforcement.ENFORCED,  # edit glob + external_directory deny
            "build": Enforcement.ENFORCED,  # ask rules
            "auto": Enforcement.ENFORCED,
        }
    if adapter == "pi":
        # 实测：plan 用 --tools 只读白名单后写/执行真的做不到；scope 无路径限制做不到；
        # build/auto 由 pi 本体默认放行，只能算 advisory
        return {
            "plan": Enforcement.ENFORCED,
            "scope": Enforcement.UNSUPPORTED,
            "build": Enforcement.ADVISORY,
            "auto": Enforcement.ADVISORY,
        }
    return {m.value: Enforcement.UNSUPPORTED for m in PermissionMode}


def audit_sink(path: str | os.PathLike[str]) -> Callable[[dict[str, Any]], None]:
    """Append-only JSONL audit sink."""
    import json

    target = real_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    def _write(entry: dict[str, Any]) -> None:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    return _write


def roots_from(paths: Iterable[str | os.PathLike[str]]) -> list[str]:
    return [str(real_path(p)) for p in paths]
