from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import agent_hub
from agent_hub.interactions import InteractionBroker
from agent_hub.permissions import PermissionPolicy, is_within
from agent_hub.testing import FakeAdapter


@pytest.fixture(autouse=True)
def _state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HUB_STATE_DIR", str(tmp_path / "state"))
    yield


def _policy(tmp_path, mode="build", **kw):
    return PermissionPolicy(mode=mode, project_root=tmp_path, **kw)


# -- permissions ------------------------------------------------------
def test_plan_denies_write_and_exec(tmp_path):
    policy = _policy(tmp_path, "plan")
    assert policy.decide("write", str(tmp_path / "a.txt")).allowed is False
    assert policy.decide("execute").allowed is False
    assert policy.decide("read", str(tmp_path / "a.txt")).allowed is True


def test_scope_only_writes_output_root(tmp_path):
    out = tmp_path / "output" / "001-x"
    out.mkdir(parents=True)
    docs = tmp_path / "docs"
    docs.mkdir()
    policy = _policy(tmp_path, "scope", write_roots=[str(out)], read_roots=[str(docs)])

    assert policy.decide("write", str(out / "case.md")).allowed is True
    assert policy.decide("read", str(docs / "spec.md")).allowed is True
    assert policy.decide("write", str(docs / "spec.md")).allowed is False
    assert policy.decide("write", str(tmp_path / "devflow" / "state.py")).allowed is False
    assert policy.decide("execute").allowed is False


def test_scope_rejects_symlink_escape(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    secret = tmp_path / "secret"
    secret.mkdir()
    (out / "link").symlink_to(secret, target_is_directory=True)
    policy = _policy(tmp_path, "scope", write_roots=[str(out)])
    assert policy.decide("write", str(out / "link" / "pwn.txt")).allowed is False
    assert is_within(out / "link" / "pwn.txt", out) is False


def test_build_asks_for_writes_and_denies_outside_project(tmp_path):
    policy = _policy(tmp_path, "build")
    assert policy.decide("write", str(tmp_path / "a.py")).allowed is None
    assert policy.decide("write", "/etc/passwd").allowed is False
    assert policy.decide("read", str(tmp_path / "a.py")).allowed is True


def test_auto_allows_everything(tmp_path):
    policy = _policy(tmp_path, "auto")
    assert policy.decide("write", "/etc/passwd").allowed is True


def test_opencode_config_compiles_modes(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    plan = _policy(tmp_path, "plan").opencode_config()["permission"]
    assert plan["edit"] == "deny" and plan["bash"] == "deny"

    scope = _policy(tmp_path, "scope", write_roots=[str(out)]).opencode_config()["permission"]
    assert scope["edit"]["*"] == "deny"
    assert scope["edit"][f"{out}/**"] == "allow"
    assert scope["external_directory"] == "deny"

    build = _policy(tmp_path, "build").opencode_config()["permission"]
    assert build["edit"] == "ask"


def test_audit_records_sources(tmp_path):
    entries = []
    policy = _policy(tmp_path, "scope", write_roots=[str(tmp_path)], audit=entries.append)
    decision = policy.decide("write", str(tmp_path / "a.txt"))
    policy.record("write", str(tmp_path / "a.txt"), decision, "policy")
    assert entries[0]["result"] == "allow"
    assert entries[0]["source"] == "policy"
    assert entries[0]["mode"] == "scope"


# -- output dir -------------------------------------------------------
def test_output_dir_sequence_and_sanitize(tmp_path):
    root = tmp_path / "output"
    first = agent_hub.allocate_output_dir(root, "登录校验补测试")
    second = agent_hub.allocate_output_dir(root, "second req")
    assert first.name == "001-登录校验补测试"
    assert second.name == "002-second-req"
    assert (first / "cases").is_dir()


def test_output_dir_rejects_path_separators(tmp_path):
    out = agent_hub.allocate_output_dir(tmp_path / "output", "../../etc/passwd")
    assert out.parent == tmp_path / "output"
    assert "/" not in out.name


def test_output_dir_concurrent_allocation(tmp_path):
    root = tmp_path / "output"
    names: list[str] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        path = agent_hub.allocate_output_dir(root, f"req {i}")
        with lock:
            names.append(path.name)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(names)) == 12
    assert sorted(int(n.split("-")[0]) for n in names) == list(range(1, 13))


def test_output_dir_windows_lock_branch(tmp_path, monkeypatch):
    from agent_hub import output_dir

    calls: list[tuple[int, int]] = []
    attempts = {"n": 0}

    class FakeMsvcrt:
        LK_NBLCK = 1
        LK_UNLCK = 2

        def locking(self, fd, mode, n):
            if mode == self.LK_NBLCK and attempts["n"] == 0:
                attempts["n"] += 1
                raise OSError("busy")
            calls.append((mode, n))

    monkeypatch.setattr(output_dir, "fcntl", None)
    monkeypatch.setattr(output_dir, "msvcrt", FakeMsvcrt())
    monkeypatch.setattr(output_dir.time, "sleep", lambda _: None)
    out = output_dir.allocate_output_dir(tmp_path / "output", "win req")
    assert out.name == "001-win-req"
    assert calls == [(1, 1), (2, 1)]


# -- sessions ---------------------------------------------------------
def test_turn_is_serialized(tmp_path):
    broker = InteractionBroker()

    async def scenario():
        adapter = FakeAdapter()
        adapter.gate = asyncio.Event()
        session = await agent_hub.aopen_session("fake", str(tmp_path), adapter=adapter, broker=broker)
        first = asyncio.create_task(session.turn("BLOCK"))
        await asyncio.sleep(0.01)
        with pytest.raises(agent_hub.SessionBusyError):
            await session.turn("two")
        adapter.gate.set()
        assert (await first).text == "released"
        await session.close()

    asyncio.run(scenario())


def test_same_session_keeps_context_sync(tmp_path):
    adapter = FakeAdapter()
    ref = agent_hub.open_session("fake", str(tmp_path), adapter=adapter)
    try:
        agent_hub.turn(ref, "remember 42")
        result = agent_hub.turn(ref, "what number")
        assert result.text.startswith("echo[2]")
        assert adapter.histories[ref.session_id] == ["remember 42", "what number"]
    finally:
        agent_hub.close_session(ref)


def test_resume_reuses_session_id(tmp_path):
    adapter = FakeAdapter()
    ref = agent_hub.open_session("fake", str(tmp_path), adapter=adapter)
    agent_hub.turn(ref, "first")
    agent_hub.close_session(ref)

    resumed = agent_hub.resume_session(ref, adapter=adapter)
    assert resumed.session_id == ref.session_id
    agent_hub.turn(resumed, "second")
    assert adapter.histories[ref.session_id] == ["first", "second"]
    agent_hub.close_session(resumed)


def test_closed_session_rejects_turns(tmp_path):
    ref = agent_hub.open_session("fake", str(tmp_path), adapter=FakeAdapter())
    agent_hub.close_session(ref)
    with pytest.raises(KeyError):
        agent_hub.turn(ref, "again")


def test_transcript_written(tmp_path):
    ref = agent_hub.open_session("fake", str(tmp_path), adapter=FakeAdapter())
    agent_hub.turn(ref, "hi")
    agent_hub.close_session(ref)
    text = open(ref.transcript_path, encoding="utf-8").read()
    assert '"turn_start"' in text and '"turn_end"' in text


# -- interactions -----------------------------------------------------
def test_permission_request_answered_from_other_thread(tmp_path):
    ref = agent_hub.open_session("fake", str(tmp_path), adapter=FakeAdapter(), permission_mode="build")
    seen: list[dict] = []

    def answer() -> None:
        for _ in range(200):
            pending = agent_hub.pending_interactions(ref)
            if pending:
                seen.extend(pending)
                agent_hub.respond(ref, pending[0]["id"], "allow")
                return
            time.sleep(0.01)

    threading.Thread(target=answer, daemon=True).start()
    result = agent_hub.turn(ref, "ASK_PERMISSION")
    agent_hub.close_session(ref)
    assert result.text == "permission:allow"
    assert seen and seen[0]["kind"] == "permission"


def test_interaction_timeout_denies(tmp_path):
    async def scenario():
        adapter = FakeAdapter()
        broker = InteractionBroker(timeout=0.05)
        session = await agent_hub.aopen_session(
            "fake", str(tmp_path), adapter=adapter, broker=broker
        )
        result = await session.turn("ASK_PERMISSION")
        records = [e for e in session.read_transcript() if e["type"] == "interaction_timeout"]
        await session.close()
        return result, records

    result, records = asyncio.run(scenario())
    assert result.text == "permission:deny"
    assert records and records[0]["kind"] == "permission"


# -- handoff ----------------------------------------------------------
def test_handoff_context_contains_parts():
    text = agent_hub.handoff_context(
        requirement="补登录校验测试",
        stage="test_gen",
        artifacts={"cases": ["a", "b"]},
        open_questions=["验收环境?"],
        reason="agent switched",
    )
    assert "补登录校验测试" in text and "test_gen" in text and "验收环境?" in text


# -- probe ------------------------------------------------------------
def test_probe_placeholders_are_not_ok():
    infos = agent_hub.probe_agents(["zcode"])
    assert infos[0].ok is False
    assert "placeholder" in " ".join(infos[0].notes)


# -- model errors -----------------------------------------------------
def test_unknown_model_error_lists_alternatives(monkeypatch):
    """模型名错误要给出可选值（最常见部署问题）。"""

    class _Conn:
        async def set_config_option(self, *a, **k):
            raise RuntimeError("model not found")

    from agent_hub.adapters.acp import _AcpSession
    from agent_hub.models import ModelInfo

    session = _AcpSession.__new__(_AcpSession)
    session._conn = _Conn()
    session.session_id = "s1"
    session.models = [ModelInfo(id="a/b", name="a/b"), ModelInfo(id="c/d", name="c/d")]
    session.capabilities = {}

    import asyncio

    with pytest.raises(ValueError) as ei:
        asyncio.run(_AcpSession.set_model(session, "nope/x"))
    assert "nope/x" in str(ei.value) and "a/b" in str(ei.value)


def test_relative_output_root_resolves_against_cwd(tmp_path):
    """相对输出根按项目目录解析（不随进程 cwd 漂移）。"""
    project = tmp_path / "proj"
    project.mkdir()
    ref = agent_hub.open_session(
        "fake", str(project), adapter=FakeAdapter(),
        requirement_title="相对路径", output_root="output",
    )
    agent_hub.close_session(ref)
    assert ref.output_dir == str(project / "output" / "001-相对路径")
    assert (project / "output" / "001-相对路径" / "cases").is_dir()


def test_unsupported_mode_is_rejected_not_silently_widened(tmp_path):
    """Pi 无法强制 scope（不能限定可写目录）→ 必须报错，不能静默按 build 跑。"""
    from agent_hub.adapters.pi import PiAdapter

    with pytest.raises(ValueError) as ei:
        agent_hub.open_session("pi", str(tmp_path), adapter=PiAdapter("/bin/true"), permission_mode="scope")
    assert "scope" in str(ei.value) and "无法强制" in str(ei.value)


def test_question_timeout_cancels_and_records_kind(tmp_path):
    """提问超时要按 cancel 收尾，不能把空字符串当回答。"""

    async def scenario():
        broker = InteractionBroker(timeout=0.05)
        session = await agent_hub.aopen_session("fake", str(tmp_path), adapter=FakeAdapter(), broker=broker)
        result = await session.turn("ASK_QUESTION")
        records = [e for e in session.read_transcript() if e["type"] == "interaction_timeout"]
        await session.close()
        return result, records

    result, records = asyncio.run(scenario())
    assert result.text == "answer:cancel"  # 超时默认值即 cancel，不伪造回答
    assert records and records[0]["kind"] == "question"


def test_elicitation_maps_answer_to_accept_and_empty_to_cancel(tmp_path):
    """ACP elicitation：有答复回 accept，无答复/超时回 cancel（不伪造空内容）。"""
    from acp import schema

    from agent_hub.adapters.acp import _AcpSession
    from agent_hub.permissions import PermissionPolicy

    async def elicit(answer: str | None):
        broker = InteractionBroker(timeout=0.05)
        sess = _AcpSession(
            adapter=None,  # type: ignore[arg-type]  # 只测回调映射，不连进程
            cwd=str(tmp_path),
            policy=PermissionPolicy(mode="build", project_root=str(tmp_path)),
        )

        async def ask(kind, question, options, **extra):
            req = broker.register("s1", kind, question, options=options, tool_call=extra.get("tool_call"))
            if answer is not None:
                broker.respond(req.id, answer)
            return (await broker.wait(req)).value

        sess.set_ask(ask)
        mode = SimpleNamespace(requested_schema=SimpleNamespace(properties={"env": {}}))
        return await sess.create_elicitation("部署环境？", mode)

    accepted = asyncio.run(elicit("dev"))
    assert isinstance(accepted, schema.AcceptElicitationResponse)
    assert accepted.content == {"env": "dev"}  # SDK 要求 dict，不是裸字符串
    assert isinstance(asyncio.run(elicit(None)), schema.CancelElicitationResponse)


def test_interaction_example_runs(tmp_path):
    """README/4.4 的交互示例必须能直接跑（假适配器，无需凭据）。"""
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "AGENT_HUB_STATE_DIR": str(tmp_path / "state")}
    proc = subprocess.run(
        [sys.executable, str(root / "examples" / "interactions.py")],
        capture_output=True, text=True, env=env, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "permission turn: permission:allow" in proc.stdout
    assert "question turn: answer:dev" in proc.stdout
    assert "timeout turn: permission:deny" in proc.stdout
