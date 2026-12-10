"""Web 契约：Agent 选择 / 模型列表 / 轮内交互端点。

只测端点契约（不驱动图、不起真实 Agent 进程）；会话里的会话标识用
monkeypatch 掉的 `_session_id` 模拟。
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from web import agent_api
from web.server import app


def _client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def no_agent_probe(monkeypatch):
    """探测走桩，避免测试真的去起 ACP 进程。"""

    def fake_list() -> list[dict]:
        return [
            {"name": "opencode", "title": "OpenCode", "ok": True, "version": "2.5.1",
             "capabilities": {"loadSession": True}, "enforcement": {"plan": "enforced"},
             "notes": []},
            {"name": "pi", "title": "Pi", "ok": False, "version": None,
             "capabilities": {"interactive": False}, "enforcement": {"build": "advisory"},
             "notes": ["pi not found in PATH"]},
        ]

    monkeypatch.setattr("devflow.agent_runtime.list_agents", fake_list)
    return fake_list


def test_list_agents_reports_enforcement(no_agent_probe):
    with _client() as c:
        r = c.get("/api/agents")
    assert r.status_code == 200
    body = r.json()
    assert [a["name"] for a in body["agents"]] == ["opencode", "pi"]
    assert body["agents"][0]["enforcement"]["plan"] == "enforced"
    assert body["agents"][1]["ok"] is False
    assert body["active"]["name"]


def test_unknown_agent_switch_rejected(no_agent_probe):
    with _client() as c:
        r = c.post("/api/agents/active", json={"name": "claude-code"})
    assert r.status_code == 404
    assert "claude-code" in r.json()["detail"]


def test_switch_agent_and_model_persist(no_agent_probe):
    from devflow.config import settings

    old_name, old_model = settings.AGENT_NAME, settings.AGENT_MODEL
    try:
        with _client() as c:
            r = c.post("/api/agents/active", json={"name": "pi", "model": "x/y"})
            assert r.status_code == 200
            assert settings.AGENT_NAME == "pi" and settings.AGENT_MODEL == "x/y"
            assert r.json()["active"] == {"name": "pi", "model": "x/y"}
    finally:
        settings.AGENT_NAME, settings.AGENT_MODEL = old_name, old_model


def test_models_endpoint_shapes_items(monkeypatch):
    class _M:
        def __init__(self, i: str) -> None:
            self.id, self.name, self.description = i, i, None

    import agent_hub

    monkeypatch.setattr(agent_hub, "list_models", lambda name, refresh=False: [_M("a/b"), _M("c/d")])
    with _client() as c:
        r = c.get("/api/agents/opencode/models?refresh=1")
    assert r.status_code == 200
    assert [m["id"] for m in r.json()["models"]] == ["a/b", "c/d"]


def test_models_endpoint_reports_probe_failure(monkeypatch):
    import agent_hub

    def boom(name, refresh=False):
        raise RuntimeError("agent not logged in")

    monkeypatch.setattr(agent_hub, "list_models", boom)
    with _client() as c:
        r = c.get("/api/agents/opencode/models")
    assert r.status_code == 400
    assert "not logged in" in r.json()["detail"]


def test_interactions_require_session(monkeypatch):
    tid = f"wagent-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(agent_api, "_session_id", lambda t: None)
    with _client() as c:
        r = c.get(f"/api/sessions/{tid}/interactions")
        assert r.status_code == 200 and r.json()["interactions"] == []
        r2 = c.post(f"/api/sessions/{tid}/interactions/ix1", json={"value": "allow_once"})
        assert r2.status_code == 409


def test_answer_unknown_interaction_404(monkeypatch):
    tid = f"wagent-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(agent_api, "_session_id", lambda t: "sid-1")
    monkeypatch.setattr("devflow.agent_runtime.respond", lambda sid, iid, v: False)
    with _client() as c:
        r = c.post(f"/api/sessions/{tid}/interactions/nope", json={"value": "allow_once"})
    assert r.status_code == 404


def test_answer_forwards_value(monkeypatch):
    tid = f"wagent-{uuid.uuid4().hex[:8]}"
    calls: list[tuple] = []
    monkeypatch.setattr(agent_api, "_session_id", lambda t: "sid-1")
    monkeypatch.setattr(
        "devflow.agent_runtime.respond",
        lambda sid, iid, v: calls.append((sid, iid, v)) or True,
    )
    with _client() as c:
        r = c.post(f"/api/sessions/{tid}/interactions/ix9", json={"value": "reject_once"})
    assert r.status_code == 200
    assert calls == [("sid-1", "ix9", "reject_once")]


def test_health_includes_agents_segment():
    with _client() as c:
        r = c.get("/api/health")
    assert r.status_code == 200
    agents = r.json()["agents"]
    assert {"active", "model", "permission_mode", "output_dir"} <= set(agents)


# ── 门禁决策写回会话 ─────────────────────────────────────────────
def test_decision_digest_carries_gate_results():
    from devflow.agent_runtime import decision_digest

    digest = decision_digest({
        "requirement_confirmed": True,
        "review_feedback": "缺少失败分支",
        "graph_type": "flowchart",
        "env_decision": "confirm",
        "checklist_context": {"checklists": [{"rel_dir": "login/2fa"}]},
        "adopted_cases": ["TC-001"],
    })
    assert "需求已确认" in digest
    assert "缺少失败分支" in digest
    assert "flowchart" in digest and "login/2fa" in digest
    assert "TC-001" not in digest and "1 条" in digest


def test_decision_digest_empty_without_decisions():
    from devflow.agent_runtime import decision_digest

    assert decision_digest({}) == ""


def test_decision_digest_is_sent_once():
    from devflow.providers.agenthub import _with_decisions

    session = {"decision_digest": "### 用户决策\n- 需求已确认"}
    once = _with_decisions(session, "做检索")
    assert once.startswith("### 用户决策") and "做检索" in once
    assert _with_decisions(session, "第二轮") == "第二轮"


def test_unconfirmed_edit_is_marked_after_turn():
    """Agent 没请求权限就改完 → 结果带「未获人工确认」提示，不假装已确认。"""
    from devflow.providers.agenthub import _had_user_confirmation

    assert _had_user_confirmation({}) is False
    assert _had_user_confirmation({"last_interactions": [{"source": "policy"}]}) is False
    assert _had_user_confirmation({"last_interactions": [{"source": "user"}]}) is True


def test_set_permission_mode_applies_to_new_sessions():
    from devflow.config import settings

    old = settings.AGENT_PERMISSION_MODE
    try:
        with _client() as c:
            r = c.post("/api/agents/mode", json={"mode": "scope"})
            assert r.status_code == 200
            assert r.json() == {"permission_mode": "scope", "applies_to": "new_sessions"}
            assert settings.AGENT_PERMISSION_MODE == "scope"
            bad = c.post("/api/agents/mode", json={"mode": "yolo"})
            assert bad.status_code == 400
    finally:
        settings.AGENT_PERMISSION_MODE = old


def test_non_git_project_edit_reports_missing_diff(tmp_path, monkeypatch):
    """非 git 项目拿不到 diff：要明确提示按 content_after 审查，不能假装有 diff。"""
    from devflow.providers import agenthub

    async def fake_run(self, project_root, session_id, prompt):
        return '{"changes": [{"file_path": "a.py", "action": "update"}], "lint": {"passed": true}}', "sid"

    (tmp_path / "a.py").write_text("print(1)\n", encoding="utf-8")
    monkeypatch.setattr(agenthub.AgentHubEditProvider, "_run", fake_run)
    out = __import__("asyncio").run(
        agenthub.AgentHubEditProvider().generate(str(tmp_path), "改一下")
    )
    assert out["changes"][0]["in_place"] is True
    assert out["changes"][0]["content_after"] == "print(1)\n"
    assert any("非 git" in n for n in out["notes"])
