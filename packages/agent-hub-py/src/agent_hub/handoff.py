"""Handoff context used when a session must be rebuilt."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

_MAX_ARTIFACT = 1200


def handoff_context(
    *,
    requirement: str,
    stage: str,
    artifacts: dict[str, Any] | None = None,
    open_questions: Iterable[str] = (),
    reason: str = "session rebuilt",
) -> str:
    """A compact, deterministic first-turn context for a new session."""
    parts = [
        f"# 会话交接（{reason}）",
        f"## 需求\n{requirement.strip()}",
        f"## 当前阶段\n{stage}",
    ]
    if artifacts:
        parts.append("## 已有产物摘要")
        for name, value in artifacts.items():
            rendered = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            if len(rendered) > _MAX_ARTIFACT:
                rendered = rendered[:_MAX_ARTIFACT] + "…"
            parts.append(f"- {name}: {rendered}")
    if open_questions:
        parts.append("## 未决问题")
        parts.extend(f"- {q}" for q in open_questions)
    parts.append("请在此基础上继续，不要重复已完成的工作。")
    return "\n\n".join(parts)
