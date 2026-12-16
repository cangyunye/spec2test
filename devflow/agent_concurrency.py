"""Agent 并发闸门：限制同时进行中的 ACP 轮次数量（跨任务全局上限）。

会话彼此独立、可并行；上限只用来防止一次涌入几十个任务把本机 Agent 进程打爆。
`AGENT_MAX_CONCURRENCY`（默认 4）可调；<=0 按 1 处理。
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

from .config import settings

_lock = threading.Lock()
_sem: threading.BoundedSemaphore | None = None
_sem_size: int | None = None


def _limit() -> int:
    try:
        return max(1, int(getattr(settings, "AGENT_MAX_CONCURRENCY", 4) or 4))
    except (TypeError, ValueError):
        return 4


def _semaphore() -> threading.BoundedSemaphore:
    global _sem, _sem_size
    limit = _limit()
    with _lock:
        if _sem is None or _sem_size != limit:
            _sem = threading.BoundedSemaphore(limit)
            _sem_size = limit
        return _sem


@contextmanager
def agent_slot() -> Iterator[None]:
    """占用一个 Agent 轮次槽；离开即释放（异常也释放）。"""
    sem = _semaphore()
    sem.acquire()
    try:
        yield
    finally:
        sem.release()


def reset_agent_concurrency() -> None:
    """测试隔离：丢弃缓存的信号量（配置变更后下一次调用重建）。"""
    global _sem, _sem_size
    with _lock:
        _sem = None
        _sem_size = None


__all__ = ["agent_slot", "reset_agent_concurrency"]
