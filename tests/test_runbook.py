"""业务线路 Runbook：teardown 验证闸门 / 指纹新鲜度 / 沉淀证据校验。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from devflow import runbook as rb
from devflow import runbook_distill as rbd


def _state(**over) -> dict:
    st = {
        "requirement": {"project_context": "订单退款", "target_modules": ["refund"]},
        "environment_id": "env1",
        "environment_doc": "环境文档 v1",
        "code_repos": [{"repo_id": "r1", "branch": "main", "commit": "abc123"}],
        "test_report": {
            "run": {"executed": True, "passed": 1, "failed": 0},
            "test_cases": [{"case_id": "TC-001", "title": "退款成功",
                            "steps": ["发起退款", "检查状态"], "expected": "退款成功"}],
        },
        "adopted_cases": ["TC-001"],
        "test_scripts": {"mode": "local_pytest", "files": ["test_generated.py"]},
    }
    st.update(over)
    return st


MD = """---
schema: 1
business: payment/refund
env_id: env1
env_doc_hash: {env_hash}
scenario_hash: {sc_hash}
repos:
- repo_id: r1
  branch: main
  commit: abc123
source_thread: w-1
adopted_at: '2026-12-16'
---

## setup
- 插入退款测试订单 <!-- src=thread:w-1 status=unverified evidence='插入退款测试订单' -->

## operation
- 调用退款接口 <!-- src=thread:w-1 status=unverified evidence='发起退款' -->

## teardown
- 删除测试退款单 <!-- src=thread:w-1 status=unverified evidence='删除' -->
- 清理锁 <!-- src=manual status=verified evidence='手跑过' -->
"""


def _md(state: dict, scenario: str = "scenario v1") -> str:
    fp = rb.fingerprint(state, scenario)
    return MD.format(env_hash=fp["env_doc_hash"], sc_hash=fp["scenario_hash"])


def _write_lib(tmp_path: Path, state: dict, md: str | None = None) -> Path:
    root = tmp_path / "lib"
    rel = "payment/refund"
    d = root / rel
    d.mkdir(parents=True, exist_ok=True)
    (d / "scenario.md").write_text("scenario v1", encoding="utf-8")
    (d / rb.runbook_filename("env1")).write_text(md or _md(state), encoding="utf-8")
    return root


class TestParseAndGate:
    def test_teardown_only_verified_injected(self, tmp_path):
        st = _state()
        doc = rb.parse_runbook_md(_md(st))
        inj = rb.injectable(doc)
        assert len(inj["teardown"]) == 1
        assert inj["teardown"][0]["text"] == "清理锁"
        text = rb.render_injection("payment/refund", "env1", doc)
        assert "清理锁" in text and "删除测试退款单" not in text
        assert "[未验证]" in text

    def test_new_steps_never_verified_default(self):
        doc = rb.parse_runbook_md("## teardown\n- 删数据\n")
        assert doc["sections"]["teardown"][0]["status"] == "unverified"
        assert rb.injectable(doc)["teardown"] == []

    def test_bad_comment_downgrades(self):
        doc = rb.parse_runbook_md(
            "## teardown\n- 删数据 <!-- src=manual status='verified 没闭合 -->\n"
        )
        assert doc["sections"]["teardown"][0]["status"] == "unverified"

    def test_write_rejects_thread_without_evidence(self, tmp_path):
        bad = _md(_state()).replace("evidence='删除' ", "")
        with pytest.raises(ValueError, match="缺少证据"):
            rb.write_runbook(tmp_path / "lib", "payment/refund", "env1", bad)


class TestFreshness:
    def test_fresh_when_all_match_and_stale_on_env_change(self):
        st = _state()
        doc = rb.parse_runbook_md(_md(st))
        assert rb.freshness(doc, st, "scenario v1")["status"] == "fresh"
        fr = rb.freshness(doc, _state(environment_doc="环境文档 v2"), "scenario v1")
        assert fr["status"] == "stale" and "环境文档已变更" in fr["diffs"]
        fr2 = rb.freshness(doc, _state(code_repos=[
            {"repo_id": "r1", "branch": "main", "commit": "def456"}]), "scenario v1")
        assert fr2["status"] == "stale" and any("r1" in d for d in fr2["diffs"])
        assert rb.freshness(doc, st, "scenario v2")["status"] == "stale"

    def test_unknown_commit_is_stale(self, tmp_path):
        st = _state(code_repos=[{"repo_id": "r1", "branch": "", "root": str(tmp_path)}])
        doc = rb.parse_runbook_md(_md(st))
        # 固化时就是 unknown -> 当前仍 unknown，但未知 commit 不允许 fresh
        assert rb.freshness(doc, st, "scenario v1")["status"] == "stale"

    def test_missing_frontmatter_stale(self):
        doc = rb.parse_runbook_md("## setup\n- x\n")
        assert rb.freshness(doc, _state(), "scenario v1")["status"] == "stale"

    def test_collect_skips_stale_body_and_no_env(self, tmp_path):
        st = _state()
        root = _write_lib(tmp_path, st)
        route, ctx = rb.collect_runbooks(st, root, ["payment/refund"])
        assert route["runbooks"][0]["status"] == "fresh"
        assert ctx and "调用退款接口" in ctx["runbooks"][0]["content"]
        route2, ctx2 = rb.collect_runbooks(_state(environment_doc="变了"), root, ["payment/refund"])
        assert route2["runbooks"][0]["status"] == "stale" and ctx2 is None
        assert rb.collect_runbooks(_state(environment_id=""), root, ["payment/refund"]) == (None, None)
        assert rb.collect_runbooks(st, root, ["no/such"]) == (None, None)


class TestRouteNode:
    def test_route_loads_fresh_runbook_into_context(self, tmp_path, monkeypatch):
        from devflow.nodes import checklist_route as cr

        st = _state()
        root = _write_lib(tmp_path, st)
        monkeypatch.setattr(cr, "resolve_root", lambda pr="": root)
        st |= {"checklist_selected": ["payment/refund"]}
        out = cr.checklist_route_match(st)
        assert out["runbook_route"]["runbooks"][0]["status"] == "fresh"
        assert out["runbook_context"]["runbooks"][0]["content"]

    def test_route_silent_when_no_environment(self, tmp_path, monkeypatch):
        from devflow.nodes import checklist_route as cr

        st = _state(environment_id="")
        root = _write_lib(tmp_path, _state())
        monkeypatch.setattr(cr, "resolve_root", lambda pr="": root)
        st |= {"checklist_selected": ["payment/refund"]}
        out = cr.checklist_route_match(st)
        assert out["runbook_route"] is None and out["runbook_context"] is None


class TestDistill:
    def _patch(self, monkeypatch, steps):
        async def fake(system, user, **kw):
            return {"steps": steps}
        monkeypatch.setattr(rbd, "invoke_json", fake)

    def test_requires_real_execution(self, tmp_path, monkeypatch):
        st = _state(test_report={"run": {"executed": False}})
        with pytest.raises(ValueError, match="没有真实测试执行记录"):
            asyncio.run(rbd.distill_runbook(st, "w-1", "payment/refund", "env1"))

    def test_evidence_must_be_verbatim_and_all_unverified(self, tmp_path, monkeypatch):
        root = tmp_path / "lib"
        (root / "payment/refund").mkdir(parents=True)
        (root / "payment/refund/scenario.md").write_text("scenario v1", encoding="utf-8")
        monkeypatch.setattr(rbd, "resolve_root", lambda pr="": root)
        self._patch(monkeypatch, [
            {"section": "teardown", "text": "按订单号删测试退款单", "evidence": "发起退款"},
            {"section": "setup", "text": "编造步骤", "evidence": "根本不存在的命令"},
        ])
        out = asyncio.run(rbd.distill_runbook(_state(), "w-1", "payment/refund", "env1"))
        p = out["preview"]
        assert p["new_steps"] == 1 and p["dropped_steps"] == 1
        assert "按订单号删测试退款单" in p["runbook_md"]
        assert "编造步骤" not in p["runbook_md"]
        assert "status=verified" not in p["runbook_md"]


class TestWebEndpoints:
    def test_distill_and_commit_routes(self, tmp_path, monkeypatch):
        import uuid

        from fastapi.testclient import TestClient

        from devflow.cli import _config
        from devflow.orchestrator import build_graph_with_providers
        from web.server import app

        lib = tmp_path / "lib"
        scenario = lib / "payment/refund/scenario.md"
        scenario.parent.mkdir(parents=True)
        scenario.write_text("scenario v1", encoding="utf-8")
        monkeypatch.setenv("DEVFLOW_CHECKLIST_ROOT", str(lib))

        async def fake_invoke(system, user, **kw):
            return {"steps": [{"section": "operation", "text": "调用退款接口", "evidence": "发起退款"}]}

        monkeypatch.setattr(rbd, "invoke_json", fake_invoke)
        tid = f"w-rb-{uuid.uuid4().hex[:8]}"
        with TestClient(app) as c:
            assert c.post("/api/sessions", json={"thread_id": tid, "artifacts_auto": False}).status_code == 200
            build_graph_with_providers().update_state(_config(thread_id=tid), {
                "requirement": {"project_context": "订单退款", "target_modules": ["refund"]},
                "environment_id": "env1",
                "environment_doc": "环境文档 v1",
                "code_repos": [{"repo_id": "r1", "branch": "main", "commit": "abc123"}],
                "test_report": {
                    "run": {"executed": True, "passed": 1, "failed": 0},
                    "test_cases": [{"case_id": "TC-001", "title": "退款成功",
                                    "steps": ["发起退款", "检查状态"], "expected": "退款成功"}],
                },
                "adopted_cases": ["TC-001"],
                "test_scripts": {"mode": "local_pytest", "files": ["test_generated.py"]},
            })

            # 404 / 400 分支
            assert c.post("/api/sessions/no-such-thread/runbook/distill",
                          json={"rel_dir": "payment/refund"}).status_code == 404
            assert c.post(f"/api/sessions/{tid}/runbook/distill",
                          json={"rel_dir": "../evil"}).status_code == 400
            assert c.post("/api/sessions/no-such-thread/runbook/commit",
                          json={"rel_dir": "payment/refund", "env_id": "env1", "runbook_md": ""}).status_code == 404

            # distill → 预览不落盘 → commit 写盘
            r = c.post(f"/api/sessions/{tid}/runbook/distill",
                       json={"rel_dir": "payment/refund"})
            assert r.status_code == 200, r.text
            preview = r.json()["preview"]
            assert preview["env_id"] == "env1" and preview["new_steps"] == 1
            assert "调用退款接口" in preview["runbook_md"]
            target = lib / "payment/refund" / rb.runbook_filename("env1")
            assert not target.exists()

            bad_md = preview["runbook_md"].replace("evidence='发起退款' ", "")
            assert c.post(f"/api/sessions/{tid}/runbook/commit", json={
                "rel_dir": "payment/refund", "env_id": "env1", "runbook_md": bad_md,
            }).status_code == 400

            ok = c.post(f"/api/sessions/{tid}/runbook/commit", json={
                "rel_dir": "payment/refund", "env_id": "env1",
                "runbook_md": preview["runbook_md"],
            })
            assert ok.status_code == 200, ok.text
            assert target.is_file() and "调用退款接口" in target.read_text(encoding="utf-8")

            # 无执行记录的会话不能蒸馏
            tid2 = f"w-rb2-{uuid.uuid4().hex[:8]}"
            assert c.post("/api/sessions", json={"thread_id": tid2, "artifacts_auto": False}).status_code == 200
            assert c.post(f"/api/sessions/{tid2}/runbook/distill", json={
                "rel_dir": "payment/refund", "env_id": "env1",
            }).status_code == 400


def test_existing_verified_teardown_downgraded_when_stale(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    d = root / "payment/refund"
    d.mkdir(parents=True)
    (d / "scenario.md").write_text("scenario v1", encoding="utf-8")
    old = _state()
    (d / rb.runbook_filename("env1")).write_text(_md(old), encoding="utf-8")
    monkeypatch.setattr(rbd, "resolve_root", lambda pr="": root)

    async def fake(system, user, **kw):
        return {"steps": [{"section": "setup", "text": "新步骤", "evidence": "TC-001"}]}

    monkeypatch.setattr(rbd, "invoke_json", fake)
    out = asyncio.run(rbd.distill_runbook(
        _state(environment_doc="环境文档 v2"), "w-2", "payment/refund", "env1"))
    p = out["preview"]
    assert p["existing"] == "stale"
    assert "清理锁" in p["runbook_md"] and "新步骤" in p["runbook_md"]
    assert "status=verified" not in p["runbook_md"]
