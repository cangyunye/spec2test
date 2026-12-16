"""多任务并发模型测试：任务级 LLM 会话隔离 + 受控并发 + SQLite checkpoint 串行化。

验证：
  1. 不同任务各自开一条 LLM ACP 会话，可真正同时推进（不被全局单会话锁串行）；
  2. 同一任务内仍串行（同一会话不并发轮次）；全局并发上限生效；
  3. 任务结束释放会话，失败/超时丢弃旧会话下次重建；
  4. checkpoint 共享单 SqliteSaver（同一把锁）+ WAL/busy_timeout，多线程并发写不报错；
  5. Web 侧 `_run_graph` 在工作线程里绑定任务作用域。
"""
from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from devflow import agent_concurrency, llm_agent, orchestrator
from devflow.config import settings
from devflow.orchestrator import build_graph_with_providers


class _FakeHost:
    def __init__(self, *, barrier: threading.Barrier | None = None, delay: float = 0.0):
        self.barrier = barrier
        self.delay = delay
        self.fail = False
        self._lock = threading.Lock()
        self.opened: list[Any] = []
        self.live: dict[str, Any] = {}
        self.prompts: list[tuple[str, str]] = []
        self.active = 0
        self.max_active = 0

    def open_session(self, agent: str, cwd: str, **kw: Any):
        ref = SimpleNamespace(session_id=f"s{len(self.opened) + 1}", agent=agent, cwd=cwd)
        self.opened.append(ref)
        self.live[ref.session_id] = ref
        return ref

    def is_live(self, sid: str) -> bool:
        return sid in self.live

    def close_session(self, ref: Any) -> None:
        self.live.pop(getattr(ref, "session_id", None), None)

    def turn(self, ref: Any, prompt: str, **kw: Any):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.prompts.append((ref.session_id, prompt))
        try:
            if self.barrier is not None:
                self.barrier.wait()
            if self.delay:
                time.sleep(self.delay)
            if self.fail:
                raise RuntimeError("fake agent failed")
            return SimpleNamespace(timed_out=False, text=f"reply:{ref.session_id}:{prompt}")
        finally:
            with self._lock:
                self.active -= 1


@pytest.fixture(autouse=True)
def _use_real_complete(monkeypatch):
    """并发单测要验证 llm_agent 真实会话管理；换回真 complete 并用假 host 隔离 Agent。"""
    import tests.conftest as cf

    if cf._ORIGINAL_LLM_COMPLETE is not None:
        monkeypatch.setattr(llm_agent, "complete", cf._ORIGINAL_LLM_COMPLETE)


def _install_host(monkeypatch, fake: _FakeHost) -> None:
    monkeypatch.setattr(llm_agent, "get_host", lambda: fake)


def test_llm_sessions_isolated_per_task_and_run_concurrently(monkeypatch):
    barrier = threading.Barrier(2, timeout=5)  # 若被全局锁串行会超时报 BrokenBarrierError
    fake = _FakeHost(barrier=barrier)
    _install_host(monkeypatch, fake)

    def worker(key: str) -> str:
        with llm_agent.task_scope(key):
            assert llm_agent.current_session_key() == key
            return llm_agent.complete(f"hello-{key}")

    with ThreadPoolExecutor(max_workers=2) as ex:
        f_a = ex.submit(worker, "task-A")
        f_b = ex.submit(worker, "task-B")
        a, b = f_a.result(timeout=10), f_b.result(timeout=10)

    assert a.startswith("reply:s") and b.startswith("reply:s")
    assert a != b  # 两条独立会话
    assert len(fake.opened) == 2
    assert fake.max_active == 2  # 真正并行
    assert fake.live == {}  # task_scope 结束释放会话
    assert llm_agent.current_session_key() is None


def test_same_session_serialized_within_task_and_global_cap(monkeypatch):
    fake = _FakeHost(delay=0.05)
    _install_host(monkeypatch, fake)
    monkeypatch.setattr(settings, "AGENT_MAX_CONCURRENCY", 4)
    agent_concurrency.reset_agent_concurrency()

    # 同一任务（同 key）两个并发调用 → 同一会话且不重叠
    with ThreadPoolExecutor(max_workers=2) as ex:
        [f.result() for f in [ex.submit(llm_agent.complete, "p1", session_key="same"),
                              ex.submit(llm_agent.complete, "p2", session_key="same")]]
    assert len(fake.opened) == 1 and fake.max_active == 1
    assert {sid for sid, _ in fake.prompts} == {"s1"}
    llm_agent.release_task("same")
    assert fake.live == {}

    # 全局并发上限 = 1：两个不同任务也只能一次跑一个
    fake.max_active = 0
    fake.opened.clear()
    fake.prompts.clear()
    monkeypatch.setattr(settings, "AGENT_MAX_CONCURRENCY", 1)
    agent_concurrency.reset_agent_concurrency()

    def run_task(key: str) -> str:
        with llm_agent.task_scope(key):
            return llm_agent.complete("x")

    with ThreadPoolExecutor(max_workers=2) as ex:
        [f.result(timeout=10) for f in [ex.submit(run_task, "oa"), ex.submit(run_task, "ob")]]
    assert fake.max_active == 1
    assert len(fake.opened) == 2  # 会话仍按任务各自独立，只是轮次受上限闸住
    assert fake.live == {}


def test_failed_turn_discards_session_and_recreates(monkeypatch):
    fake = _FakeHost()
    fake.fail = True
    _install_host(monkeypatch, fake)

    from devflow.errors import DevFlowError

    with pytest.raises(DevFlowError):
        llm_agent.complete("boom", session_key="err")
    assert len(fake.opened) == 1 and fake.live == {}

    fake.fail = False
    reply = llm_agent.complete("ok", session_key="err")
    assert reply.startswith("reply:s2")
    assert len(fake.opened) == 2
    llm_agent.release_task("err")
    assert fake.live == {}


def test_llm_task_scope_contextvar_flows_into_langgraph_node():
    from langgraph.graph import END, START, StateGraph
    from typing import TypedDict

    seen: list[Any] = []

    class S(TypedDict):
        pass

    def node(state):
        seen.append(llm_agent.current_session_key())
        return {}

    g = StateGraph(S)
    g.add_node("n", node)
    g.add_edge(START, "n")
    g.add_edge("n", END)
    app = g.compile()
    with llm_agent.task_scope("graph-task"):
        list(app.stream({}))
    assert seen == ["graph-task"]


def test_checkpoint_shared_saver_wal_and_concurrent_writes():
    conn = orchestrator._get_sqlite_conn()
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    s1, s2 = orchestrator._get_checkpointer(), orchestrator._get_checkpointer()
    assert s1 is s2 and s1.lock is s2.lock

    def write(i: int) -> str:
        g = build_graph_with_providers()
        cfg = {"configurable": {"thread_id": f"conc-{i}"}}
        g.update_state(cfg, {"requirement": {"project_context": f"project-{i}"}})
        return str(g.get_state(cfg).values["requirement"]["project_context"])

    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(write, range(12)))
    assert results == [f"project-{i}" for i in range(12)]
    # 跨连接读取也能看到全部（WAL + 写锁串行后无损坏）
    with sqlite3.connect(str(settings.CHECKPOINT_SQLITE_PATH)) as c:
        n = c.execute("SELECT COUNT(DISTINCT thread_id) FROM checkpoints WHERE thread_id LIKE 'conc-%'").fetchone()[0]
    assert n == 12


@pytest.mark.asyncio
async def test_web_run_graph_binds_task_scope(monkeypatch):
    from devflow.artifacts_docs import sync_artifacts
    import web.server as ws

    seen: list[Any] = []

    class FakeGraph:
        def stream(self, input_msg, config, stream_mode):
            seen.append(llm_agent.current_session_key())
            return iter(())

        def get_state(self, cfg):
            return SimpleNamespace(values={"artifacts_auto": False})

    class FakeBus:
        def __init__(self):
            self.seq = 0
            self.buffer: list[Any] = []
            self.subscribers: set[Any] = set()
            self.stop_requested = False
            self.running = True

    bus = FakeBus()
    lock = asyncio.Lock()
    await lock.acquire()  # start_run 的契约：进入 _run_graph 前已持锁，结尾释放
    await ws._run_graph(FakeGraph(), "tid-conc", {"messages": []}, bus, lock)
    assert seen == ["tid-conc"]
    assert bus.buffer[-1][1]["type"] == "stream_end"
    assert not bus.running
