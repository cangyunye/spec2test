"""Web 导出筛选（仅已采纳用例）+ 删除任意测试场景。"""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from devflow.artifacts_docs import sync_artifacts
from devflow.orchestrator import build_graph_with_providers
from devflow.schemas import empty_requirement
from web.server import _config, app


def _setup_done_session(client: TestClient, tmp_path) -> tuple[str, dict]:
    tid = f"w-expf-{uuid.uuid4().hex[:8]}"
    r = client.post("/api/sessions", json={"thread_id": tid, "artifacts_auto": False})
    assert r.status_code == 200, r.text
    graph = build_graph_with_providers()
    cfg = _config(thread_id=tid)
    req = empty_requirement()
    req.update({"project_context": "导出筛选测试", "acceptance_criteria": ["AC1"]})
    report = {
        "overview": "概述",
        "test_cases": [
            {"case_id": "TC-001", "title": "已采纳的场景", "steps": "1. do", "expected": "ok",
             "priority": "P0", "case_type": "正向", "tier": "functional", "target": "mod",
             "origin": "ai", "rationale": "功能"},
            {"case_id": "TC-002", "title": "未采纳的场景", "steps": "2. do", "expected": "no",
             "priority": "P1", "case_type": "反向", "tier": "functional", "target": "mod",
             "origin": "ai", "rationale": "边界"},
        ],
        "run": {"executed": True, "passed": 1, "failed": 0},
    }
    state = {
        "requirement": req,
        "requirement_confirmed": True,
        "current_stage": "done",
        "test_report": report,
        "adopted_cases": ["TC-001"],
        "artifact_dir": str(tmp_path / "docs"),
        "artifacts_auto": False,
    }
    graph.update_state(cfg, state)
    return tid, state


def test_exports_filter_adopted_only(tmp_path):
    with TestClient(app) as client:
        tid, _state = _setup_done_session(client, tmp_path)

        c = client.get(f"/api/sessions/{tid}/export?format=csv&adopted_only=1")
        assert c.status_code == 200
        assert "已采纳的场景" in c.text and "未采纳的场景" not in c.text

        j = client.get(f"/api/sessions/{tid}/export?format=json&adopted_only=1")
        assert j.status_code == 200
        cases = j.json()["test_report"]["test_cases"]
        assert [x["case_id"] for x in cases] == ["TC-001"]

        m = client.get(f"/api/sessions/{tid}/export?format=md&adopted_only=1")
        assert m.status_code == 200
        assert "已采纳的场景" in m.text and "未采纳的场景" not in m.text

        d = client.get(f"/api/sessions/{tid}/export?format=cases&adopted_only=1")
        assert d.status_code == 200
        assert "TC-001" in d.text and "TC-002" not in d.text

        # 未加筛选参数：完整导出
        full = client.get(f"/api/sessions/{tid}/export?format=csv")
        assert "TC-001" in full.text and "TC-002" in full.text

        # 明确 case_ids 优先于 adopted_only
        pick = client.get(f"/api/sessions/{tid}/export?format=csv&adopted_only=1&case_ids=TC-002")
        assert "TC-002" in pick.text and "TC-001" not in pick.text


def test_delete_any_case_and_clears_adopted(tmp_path):
    with TestClient(app) as client:
        tid, _state = _setup_done_session(client, tmp_path)
        # 删除 AI 用例成功；再从 state 移除采纳记录
        r = client.delete(f"/api/sessions/{tid}/cases/TC-001")
        assert r.status_code == 200, r.text
        ids = [c["case_id"] for c in r.json()["report"]["test_cases"]]
        assert ids == ["TC-002"]
        vals = build_graph_with_providers().get_state(_config(thread_id=tid)).values
        assert "TC-001" not in (vals.get("adopted_cases") or [])
        # 删除后仅采纳导出没有可导出的用例（空列表）
        j = client.get(f"/api/sessions/{tid}/export?format=json&adopted_only=1")
        assert j.json()["test_report"]["test_cases"] == []
