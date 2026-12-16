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


def test_env_review_endpoint_gone():
    """环境确认门禁已删除：载荷端点下线。"""
    with _client() as client:
        assert client.get("/api/sessions/no-such-thread-env/env-review").status_code in (404, 405)


def test_gate_nodes_only_two_human_gates():
    assert _GATE_NODES == {"requirement_review", "review"}
    cmd = _gate_resume("confirm", "", "", {"project_context": "x"})
    assert isinstance(cmd, Command)
    assert cmd.resume == {"decision": "confirm", "fields": {"project_context": "x"}}
    assert _gate_resume("approve").resume == "approve"
