"""Web 端测试环境门禁：会话创建预填 / env-review 载荷端点 / 门禁 resume 映射。

只测不驱动图的端点（驱动图会按 .env 里的 provider 真跑，那是 e2e 环境的事）；
门禁后的推进逻辑已在 tests/test_env_gate.py 用 mock provider 覆盖。
"""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from langgraph.types import Command

from devflow.orchestrator import build_graph_with_providers
from devflow.testenv import local_platform_id
from web.server import _config, _gate_resume, _GATE_NODES, app

LOCAL = local_platform_id()


def _client() -> TestClient:
    return TestClient(app)


def test_create_session_prefills_env_profile():
    tid = f"wenv-{uuid.uuid4().hex[:8]}"
    with _client() as client:
        resp = client.post("/api/sessions", json={
            "thread_id": tid,
            "set_env": ["platform=windows", "encoding=gbk",
                        "databases=name=order_test kind=mysql host=10.0.0.5 port=3306"],
        })
        assert resp.status_code == 200 and resp.json()["thread_id"] == tid
        snap = client.get(f"/api/sessions/{tid}").json()
    profile = snap["values"]["env_profile"]
    assert profile["platform"] == "windows" and profile["encoding"] == "gbk"
    assert profile["databases"][0]["host"] == "10.0.0.5"


def test_env_review_endpoint_pending_payload(tmp_path):
    """把流程用 mock provider 推到环境门禁，再调载荷端点（端点只读 state，不跑图）。"""
    from tests.test_stage3_e2e import _mock_providers
    from tests.test_env_gate import _requirement

    tid = f"wenv-{uuid.uuid4().hex[:8]}"
    graph = build_graph_with_providers(_mock_providers())
    cfg = _config(thread_id=tid)
    state = {"messages": [], "requirement": _requirement(str(tmp_path))}
    for payload in (state, Command(resume="confirm"), Command(resume="flowchart"),
                    Command(resume="approve")):
        list(graph.stream(payload, cfg, stream_mode="updates"))
    assert "env_review" in (graph.get_state(cfg).next or [])

    with _client() as client:
        body = client.get(f"/api/sessions/{tid}/env-review")
    assert body.status_code == 200
    payload = body.json()
    assert payload["pending"] is True and payload["type"] == "env_review"
    assert payload["mode"] == "with_code"
    assert payload["automation"]["id"]
    keys = [f["key"] for f in payload["fields"]]
    assert "platform" in keys and "encoding" in keys
    platform_field = next(f for f in payload["fields"] if f["key"] == "platform")
    assert platform_field["kind"] == "select" and platform_field["options"]
    assert platform_field["auto"] is True  # 自动填充的标出来，等人核对
    assert payload["preflight"]["ran"] is True


def test_env_review_endpoint_missing_session():
    with _client() as client:
        resp = client.get("/api/sessions/no-such-thread-env/env-review")
    assert resp.status_code == 404


def test_env_gate_registered_and_resume_mapping():
    assert "env_review" in _GATE_NODES
    cmd = _gate_resume("confirm", "", "", {"platform": "windows", "encoding": "gbk"})
    assert isinstance(cmd, Command)
    assert cmd.resume == {"decision": "confirm",
                          "fields": {"platform": "windows", "encoding": "gbk"}}
    assert _gate_resume("skip").resume == "skip"
    assert _gate_resume("recheck", "", "", {"toolchain": ["python"]}).resume == {
        "decision": "recheck", "fields": {"toolchain": ["python"]},
    }
