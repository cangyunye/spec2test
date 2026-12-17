"""Web 会话列表标题优先级（纯函数测试，不依赖 DB / LLM）。

优先级：state.session_title（澄清阶段 LLM 起名）→ project_context 截断 → 首条用户消息。
运行: pytest -v tests/test_web_sessions.py
"""
from __future__ import annotations

from web.server import (
    _binding_summary,
    _checkpoint_iso,
    _env_name_from_doc,
    _gate_from_next,
    _session_status,
    _session_title,
)


def test_prefers_session_title_from_state():
    assert _session_title({"session_title": "计算器科学计算"}) == "计算器科学计算"


def test_falls_back_to_project_context_truncation():
    vals = {"session_title": "", "requirement": {"project_context": "A" * 50}}
    assert _session_title(vals) == "A" * 30


def test_falls_back_to_context_when_title_blank():
    vals = {"session_title": "   ", "requirement": {"project_context": "订单导出 Excel"}}
    assert _session_title(vals) == "订单导出 Excel"


def test_empty_when_nothing_available():
    assert _session_title({}) == ""
    assert _session_title({"requirement": {}}) == ""


def test_gate_and_status_derivation():
    assert _gate_from_next(["requirement_review"]) == "requirement_review"
    assert _gate_from_next(["review"]) == "human_review"
    assert _gate_from_next([]) is None
    assert _session_status(running=True, gate=None, stage="clarify", next_nodes=[], resumable=False) == "running"
    assert _session_status(running=False, gate="review", stage="test", next_nodes=["review"], resumable=False) == "waiting_gate"
    assert _session_status(running=False, gate=None, stage="done", next_nodes=[], resumable=False) == "done"
    assert _session_status(running=False, gate=None, stage="test", next_nodes=[], resumable=True) == "resumable"
    assert _session_status(running=False, gate=None, stage="clarify", next_nodes=[], resumable=False) == "active"


def test_binding_summary_and_checkpoint_time():
    doc = "---\nname: 测试环境 A\nkind: test\n---\n正文"
    assert _env_name_from_doc("qa", doc) == "测试环境 A"
    assert _env_name_from_doc("", doc) == ""
    assert _env_name_from_doc("qa", "") == "qa"
    b = _binding_summary({
        "environment_id": "qa", "environment_doc": doc,
        "code_repos": [{"repo_id": "order", "name": "订单", "source": "local", "branch": "main", "root": "/x"}],
    })
    assert b["environment_name"] == "测试环境 A"
    assert b["code_repos"] == [{"repo_id": "order", "name": "订单", "source": "local", "branch": "main"}]
    assert _checkpoint_iso("not-a-uuid") == ""
    assert _checkpoint_iso("1f1f8e89-e75d-6c94-800c-2bec6a41a30c").startswith("2026-12-16")


def test_list_sessions_exposes_workbench_fields():
    from fastapi.testclient import TestClient

    from web.server import app

    tid = f"w-wbfields-{__import__('uuid').uuid4().hex[:8]}"
    c = TestClient(app)  # 不触发 startup（避免真实 Agent 连通性检查拖慢单测）
    try:
        r = c.post("/api/sessions", json={"thread_id": tid, "artifacts_auto": False})
        assert r.status_code == 200
        entry = next(e for e in c.get("/api/sessions").json() if e["thread_id"] == tid)
        for key in ("status", "gate", "environment_id", "environment_name", "code_repos", "updated_at"):
            assert key in entry
        assert entry["status"] in ("active", "done") and entry["gate"] is None
        assert entry["updated_at"].startswith("20")
    finally:
        c.close()
        from devflow.orchestrator import _get_sqlite_conn, checkpoint_lock

        with checkpoint_lock():
            conn = _get_sqlite_conn()
            conn.execute("DELETE FROM checkpoints WHERE thread_id = ?", (tid,))
            conn.execute("DELETE FROM writes WHERE thread_id = ?", (tid,))
            conn.commit()


def test_create_session_persists_checklist_business_and_rejects_bad_path():
    from fastapi.testclient import TestClient

    from web.server import app

    tid = f"w-wfbiz-{__import__('uuid').uuid4().hex[:8]}"
    c = TestClient(app)
    try:
        r = c.post("/api/sessions", json={
            "thread_id": tid, "artifacts_auto": False,
            "checklist_businesses": ["payment/refund", "payment/refund"],
        })
        assert r.status_code == 200, r.text
        vals = c.get(f"/api/sessions/{tid}").json()["values"]
        assert vals["checklist_selected"] == ["payment/refund"]
        bad = c.post("/api/sessions", json={
            "thread_id": f"{tid}-bad", "checklist_businesses": ["../evil"],
        })
        assert bad.status_code == 400
    finally:
        c.close()
        from devflow.orchestrator import _get_sqlite_conn, checkpoint_lock

        with checkpoint_lock():
            conn = _get_sqlite_conn()
            conn.execute("DELETE FROM checkpoints WHERE thread_id = ?", (tid,))
            conn.execute("DELETE FROM writes WHERE thread_id = ?", (tid,))
            conn.commit()


def test_doc_extract_and_requirement_review_routes():
    from fastapi.testclient import TestClient

    from web.server import app

    tid = f"w-routes-{__import__('uuid').uuid4().hex[:8]}"
    c = TestClient(app)
    try:
        r = c.post("/api/doc/extract", files={"file": ("req.md", "需求正文".encode(), "text/markdown")})
        assert r.status_code == 200 and r.json()["text"] == "需求正文"
        bad = c.post("/api/doc/extract", files={"file": ("req.exe", b"x", "application/octet-stream")})
        assert bad.status_code == 415

        assert c.post("/api/sessions", json={"thread_id": tid, "artifacts_auto": False}).status_code == 200
        rr = c.get(f"/api/sessions/{tid}/requirement-review")
        assert rr.status_code == 200 and rr.json()["pending"] is False
        assert c.get("/api/sessions/no-such-thread/requirement-review").status_code == 404
        dismissed = c.post(f"/api/sessions/{tid}/distill/dismiss")
        assert dismissed.status_code == 200 and dismissed.json()["dismissed"] is True
        assert c.get(f"/api/sessions/{tid}").json()["values"]["distill_dismissed"] is True
    finally:
        c.close()


def test_checklist_tree_and_library_roots_routes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from devflow.checklist.library import write_checklist
    from web.server import app

    lib = tmp_path / "lib"
    monkeypatch.setenv("DEVFLOW_CHECKLIST_ROOT", str(lib))
    write_checklist(
        lib, "payment",
        "---\nname: 支付\ndescription: 支付需求\nkeywords: [支付]\n---\n## 使用场景\n支付测试\n",
        "---\nbusiness: payment\nupdated: '2026-12-17'\nsources: []\n---\n## 正向\n- [P0] 支付成功入账\n",
    )
    tid = f"w-tree-{__import__('uuid').uuid4().hex[:8]}"
    c = TestClient(app)
    try:
        assert c.post("/api/sessions", json={"thread_id": tid, "artifacts_auto": False}).status_code == 200
        tree = c.get(f"/api/sessions/{tid}/checklist-tree")
        assert tree.status_code == 200
        body = tree.json()
        assert body["root"] == str(lib)
        assert body["tree"]
        assert c.get("/api/sessions/no-such-thread/checklist-tree").status_code == 404
        roots = c.get("/api/library/roots")
        assert roots.status_code == 200
        assert roots.json()["default"] == str(lib) and isinstance(roots.json()["roots"], list)
    finally:
        c.close()


def test_library_node_api_found_and_404(tmp_path):
    from fastapi.testclient import TestClient

    from devflow.checklist.library import write_checklist
    from web.server import app

    write_checklist(
        tmp_path,
        "payment",
        "---\nname: 支付\n---\n## 使用场景\n支付",
        "## 正向\n- [P0] 支付成功",
    )
    c = TestClient(app)
    r = c.get("/api/library/node", params={"rel_dir": "payment", "library_root": str(tmp_path)})
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "支付"
    assert body["sections"][0]["items"][0]["priority"] == "P0"
    missing = c.get("/api/library/node", params={"rel_dir": "nope", "library_root": str(tmp_path)})
    assert missing.status_code == 404
