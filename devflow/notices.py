"""通知（notice）：面向用户的非对话信息。

通知走独立 UI 渠道（state.notices 持久 + SSE notice 事件实时），**绝不进 messages**——
LLM 抽取与压缩永远看不到它，对话流里只留真实对话。条目形如
{id, level: info|warn, text, at}；前端按 id 对「实时事件」与「会话回放」去重，
所以同一条通知重复推送没有副作用。
"""
from __future__ import annotations

import time
import uuid
from typing import Any

# state.notices 的保留上限（防 checkpoint 越积越大）
NOTICE_KEEP = 50


def make_notice(level: str, text: str) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex[:8], "level": level, "text": text, "at": time.time()}


def append_notices(existing: Any, new: list[dict[str, Any]], *, keep: int = NOTICE_KEEP) -> list[dict[str, Any]]:
    """把新通知接到已有通知后面，只保留最近 keep 条（非法条目丢弃）。"""
    kept = [n for n in (existing or []) if isinstance(n, dict)]
    return (kept + [n for n in new if isinstance(n, dict)])[-keep:]


def first_run_notice(*, env_path: Any = None) -> str | None:
    """无 .env 时返回启动提示文案；已配置返回 None。uvicorn 启动时打印一次。"""
    from pathlib import Path

    env_path = Path(env_path) if env_path else Path(".env")
    if env_path.exists():
        return None
    bar = "═" * 62
    return (
        f"\n{bar}\n"
        "⚠  未检测到 .env —— 服务将以 Mock 模式运行（LLM 输出为演示数据）\n"
        "   手动配置：cp .env.example .env 后填入 Agent 与模型配置\n"
        f"{bar}"
    )
