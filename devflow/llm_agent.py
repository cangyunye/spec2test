"""LLM 调用的唯一通道：ACP Agent 会话（按任务隔离，可并发）。

- 澄清 / 制图 / 用例 / 脑补等「纯 LLM」步骤不直连任何供应商端点：在 plan 模式的
  ACP 会话里追加轮次；会话 cwd 是空临时目录，不读项目代码。
- **每个任务一条独立 LLM 会话**：任务键来自 `task_scope(thread_id)`（ContextVar），
  没有 scope 时归入 `"default"`（如 `check-llm`）。不同任务互不阻塞，可并发；
  同一任务内同一会话仍串行（同一线程锁），全局并发数由 `agent_slot` 限流。
- 任务作用域结束（一轮 graph stream 跑完）即关闭该任务会话，避免会话泄漏和
  跨任务上下文串味；出错/超时会丢弃该任务会话，下次重开。
"""
from __future__ import annotations

import tempfile
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

from agent_hub import SessionRef, get_host

from .agent_concurrency import agent_slot
from .config import settings
from .errors import DevFlowError, wrap_exception

DEFAULT_KEY = "default"

_CURRENT_KEY: ContextVar[str | None] = ContextVar("devflow_llm_task_key", default=None)
_meta_lock = threading.Lock()
# key -> {"ref": SessionRef | None, "lock": threading.Lock}
_sessions: dict[str, dict[str, Any]] = {}
_cwd = ""


def _base_cwd() -> str:
    global _cwd
    with _meta_lock:
        if not _cwd:
            _cwd = tempfile.mkdtemp(prefix="devflow-llm-")
        return _cwd


def current_session_key() -> str | None:
    """当前上下文绑定的任务键（测试 / 诊断用）。"""
    return _CURRENT_KEY.get()


def _entry(key: str) -> dict[str, Any]:
    with _meta_lock:
        item = _sessions.get(key)
        if item is None:
            item = {"ref": None, "lock": threading.Lock()}
            _sessions[key] = item
        return item


def _open_session() -> SessionRef:
    cwd = _base_cwd()
    return get_host().open_session(
        settings.AGENT_NAME,
        cwd,
        permission_mode="plan",
        mode="plan",
        model=settings.AGENT_MODEL or None,
        read_roots=[cwd],
        timeout=float(settings.AGENT_TURN_TIMEOUT_SEC),
    )


def _ensure_ref(entry: dict[str, Any]) -> SessionRef:
    host = get_host()
    ref = entry.get("ref")
    if ref is not None and host.is_live(ref.session_id):
        return ref
    ref = _open_session()
    entry["ref"] = ref
    return ref


def _discard_ref(entry: dict[str, Any]) -> None:
    ref = entry.get("ref")
    entry["ref"] = None
    if ref is not None:
        try:
            get_host().close_session(ref)
        except Exception:  # noqa: BLE001 - 关闭幂等，失败不掩盖原错误
            pass


def complete(
    prompt: str,
    *,
    timeout: float | None = None,
    session_key: str | None = None,
) -> str:
    """在当前（或指定）任务的 LLM 会话里追加一轮，返回纯文本（同步，调用方放线程）。

    任务键优先级：显式 `session_key` > `task_scope()` 绑定的 ContextVar > `"default"`。
    同一任务串行；不同任务仅受全局 `AGENT_MAX_CONCURRENCY` 并发闸门限制。
    """
    key = session_key or _CURRENT_KEY.get() or DEFAULT_KEY
    entry = _entry(key)
    with entry["lock"]:
        try:
            ref = _ensure_ref(entry)
            with agent_slot():
                result = get_host().turn(
                    ref,
                    prompt,
                    timeout=timeout or float(settings.LLM_DEADLINE_TOTAL_SEC or 600),
                    submit_timeout=float(settings.AGENT_TURN_TIMEOUT_SEC),
                )
        except DevFlowError:
            _discard_ref(entry)
            raise
        except Exception as e:  # noqa: BLE001 - 统一映射成 DevFlowError，上层决定 mock 兜底
            _discard_ref(entry)
            raise wrap_exception(e, context="llm.agent") from e
        if result.timed_out:
            _discard_ref(entry)
            raise wrap_exception(TimeoutError("Agent 轮次超时"), context="llm.agent")
        return result.text


def release_task(session_key: str) -> None:
    """关闭并移除指定任务的 LLM 会话（任务结束 / 测试隔离）。"""
    item = _entry(session_key)
    with item["lock"]:
        _discard_ref(item)
    with _meta_lock:
        if _sessions.get(session_key) is item:
            _sessions.pop(session_key, None)


@contextmanager
def task_scope(session_key: str) -> Iterator[str]:
    """把一段 graph 推进绑定到任务键，结束（含异常）时释放其 LLM 会话。"""
    token = _CURRENT_KEY.set(str(session_key))
    try:
        yield str(session_key)
    finally:
        _CURRENT_KEY.reset(token)
        try:
            release_task(str(session_key))
        except Exception:  # noqa: BLE001 - 释放会话失败不影响主流程
            pass


def reset() -> None:
    """测试隔离 / 配置变更后丢弃全部会话。"""
    with _meta_lock:
        keys = list(_sessions)
    for key in keys:
        try:
            release_task(key)
        except Exception:  # noqa: BLE001
            pass
    with _meta_lock:
        _sessions.clear()


__all__ = [
    "DEFAULT_KEY",
    "complete",
    "current_session_key",
    "release_task",
    "reset",
    "task_scope",
]
