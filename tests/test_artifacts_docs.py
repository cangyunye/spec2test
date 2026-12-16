"""交付文档产物（SUMMARY / SPEC / CASES / TASKS）测试。

覆盖：
  1. 四份文档渲染：老板摘要 / 语言无关设计方案 / 测试用例 / 任务 checklist
  2. 自动同步开关与人工编辑保护（人改过的文档不被覆盖、删除后可再生）
  3. handoff 注入：test_gen / code_gen 读取磁盘上的 SPEC/CASES/TASKS
  4. 可选图示：mermaid / off / archify（成功、失败降级、缓存不重复调）
  5. Web 端点：会话创建产物偏好、文档下载与文档包 zip
"""
from __future__ import annotations

import io
import json
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from devflow.artifacts_docs import (
    handoff_context,
    render_cases,
    render_spec,
    render_summary,
    render_tasks,
    sync_artifacts,
)
from devflow.config import settings
from devflow.nodes.provider_nodes import make_code_gen_node, make_test_gen_node
from devflow.providers import (
    MockCodeEdit,
    MockCodeGraphRender,
    MockCodeSearch,
    MockTestGen,
    Providers,
)
from devflow.providers.base import TestGenProvider
from devflow.schemas import empty_requirement
from web.server import _config, build_graph_with_providers, app


def _rich_state(tmp_path: Path) -> dict[str, Any]:
    req = empty_requirement()
    req.update({
        "req_type": "new_feature",
        "project_context": "订单退款系统，新增部分退款能力",
        "target_modules": ["refund", "order"],
        "existing_code_accessible": True,
        "project_root": str(tmp_path),
        "io_constraints": {"input": "退款单号 + 金额", "output": "退款结果 JSON"},
        "edge_cases": ["退款金额超过实付", "订单已发货"],
        "acceptance_criteria": ["部分退款成功", "超额退款被拒绝", "重复退款幂等"],
    })
    return {
        "messages": [],
        "requirement": req,
        "requirement_confirmed": True,
        "requirement_sources": {"edge_cases": "inferred", "project_context": "user"},
        "session_title": "订单部分退款",
        "current_stage": "test",
        "artifact_dir": str(tmp_path / "docs"),
        "artifacts_auto": True,
        "diagram_mode": "mermaid",
        "logic_graph": {
            "graph_id": "graph-abc",
            "graph_type": "flowchart",
            "mermaid_source": "flowchart TD\n  A[提交退款] --> B[校验金额]\n  B --> C[写退款单]",
            "nodes": [
                {"node_id": "n-1", "label": "提交退款", "node_type": "function",
                 "is_modified": True, "code_ref": {"file_path": "src/refund.py", "symbol": "refund"}},
                {"node_id": "n-2", "label": "校验金额", "node_type": "condition",
                 "is_modified": False, "code_ref": None},
            ],
            "edges": [
                {"edge_id": "e-1", "from_node": "n-1", "to_node": "n-2",
                 "edge_type": "condition", "condition": "金额合法", "is_modified": True},
            ],
        },
        "env_profile": {"platform": "linux", "deploy_form": "web_service", "encoding": "utf-8",
                        "prohibitions": ["禁止直连生产库"]},
        "env_preflight": {"ran": True, "checks": [
            {"id": "python.interpreter", "label": "Python 解释器", "status": "ok"},
            {"id": "encoding", "label": "文件编码", "status": "warn", "detail": "混合编码"},
        ], "counts": {"ok": 1, "warn": 1, "fail": 0}},
        "checklist_context": {"checklists": [{"rel_dir": "payment/refund", "name": "退款"}]},
        "checklist_route": {"status": "matched", "decision": "confirm", "selected": ["payment/refund"]},
        "code_changes": [
            {"file_path": "src/refund.py", "action": "update", "lint_passed": True, "test_passed": True},
            {"file_path": "src/order.py", "action": "update", "lint_passed": True, "test_passed": None},
        ],
        "code_apply": {"applied": True, "files": ["src/refund.py"]},
        "test_report": {
            "overview": "覆盖部分退款主流程与超额边界。",
            "self_check": ["已覆盖超额退款边界"],
            "test_cases": [
                {"case_id": "TC-001", "priority": "P0", "case_type": "正向", "tier": "functional",
                 "title": "部分退款成功", "target": "refund", "precondition": "订单已支付",
                 "steps": "1. 提交退款 30 元\n2. 查询退款状态", "expected": "退款成功且金额正确",
                 "data_requirement": "订单金额 100 元", "rationale": "功能:部分退款", "origin": "manual"},
                {"case_id": "TC-002", "priority": "P1", "case_type": "边界值", "tier": "functional",
                 "title": "超额退款被拒绝", "target": "refund", "precondition": "订单已支付",
                 "steps": "1. 提交退款 200 元", "expected": "返回超额错误",
                 "data_requirement": "", "rationale": "边界:超额", "origin": "ai"},
                {"case_id": "TC-003", "priority": "P0", "case_type": "正向", "tier": "functional",
                 "title": "订单状态联动", "target": "order", "precondition": "退款成功",
                 "steps": "1. 查询订单状态", "expected": "状态更新为部分退款",
                 "data_requirement": "", "rationale": "功能:订单", "origin": "ai"},
            ],
            "run": {"executed": True, "passed": 2, "failed": 1, "errors": 0, "skipped": 0,
                    "duration_sec": 1.2, "failures": [{"id": "tests/test_refund.py::test_bad",
                                                         "message": "assert 1 == 2"}]},
        },
        "test_scripts": {"generated": True, "dir": str(tmp_path / ".devflow_tests"),
                         "files": ["test_generated.py"]},
        "adopted_cases": ["TC-001"],
        "review_feedback": None,
        "last_error": None,
    }


def test_render_four_docs_for_boss_design_cases_tasks(tmp_path):
    state = _rich_state(tmp_path)
    summary = render_summary("t-1", state)
    spec = render_spec("t-1", state, {"mode": "mermaid"})
    cases = render_cases("t-1", state)
    tasks = render_tasks("t-1", state)

    # 老板摘要：结论、进度、风险、产物索引
    assert "# 交付摘要" in summary
    assert "订单部分退款" in summary
    assert "[x] **需求澄清与确认**" in summary
    assert "[ ] **人工验收**" in summary
    assert "AI 推断" in summary and "edge_cases" in summary
    assert "混合编码" in summary  # 预检警告进风险
    assert "失败测试" in summary and "test_bad" in summary
    assert "[SPEC.md](SPEC.md)" in summary and "[CASES.md](CASES.md)" in summary

    # 设计方案：语言无关契约 + 图 + 验收标准
    assert "语言无关" in spec
    assert "输入输出契约" in spec and "退款单号 + 金额" in spec
    assert "节点" in spec and "`n-1`" in spec and "提交退款" in spec
    assert "### 4.2 关系 / 流转" in spec and "金额合法" in spec
    assert "```mermaid" in spec and "flowchart TD" in spec
    assert "- [ ] 部分退款成功" in spec
    assert "src/refund.py" in spec and "实现落点" in spec
    assert "禁止事项：禁止直连生产库" in spec

    # 测试用例：可直接做功能验证的明细 + 回归标记
    assert "# 测试用例（CASES）" in cases
    assert "## 模块：refund" in cases and "## 模块：order" in cases
    assert "### TC-001 · 部分退款成功" in cases
    assert "回归：是" in cases  # 人工/P0
    assert "1. 提交退款 30 元" in cases and "预期结果：退款成功且金额正确" in cases
    assert "来源：人工" in cases and "来源：AI" in cases

    # 任务清单：可勾选状态 + 验收/验证方式
    assert "# 计划与任务清单（TASKS）" in tasks
    assert "- [x] **T1 需求澄清与确认**" in tasks
    assert "修改 `src/refund.py`（update）" in tasks
    assert "验证 `refund` 功能（2 条用例）" in tasks
    assert "对照 CASES.md" in tasks and "TC-001" in tasks
    assert "- [ ] **" in tasks  # 失败未通过时测试任务未勾
    assert "passed=2 failed=1" in tasks


def test_sync_writes_docs_and_respects_auto_switch(tmp_path):
    state = _rich_state(tmp_path)
    docs_dir = tmp_path / "docs"

    off = state | {"artifacts_auto": False}
    res = sync_artifacts("t-off", off, docs_dir=docs_dir)
    assert res["skipped"] is True
    assert not docs_dir.exists()

    # 显式导出（force=True）即使关了自动同步也生成
    res = sync_artifacts("t-off", off, docs_dir=docs_dir, force=True)
    assert set(res["written"]) == {"SUMMARY.md", "SPEC.md", "CASES.md", "TASKS.md"}
    for name in ("SUMMARY.md", "SPEC.md", "CASES.md", "TASKS.md"):
        assert (docs_dir / name).is_file()
    manifest = json.loads((docs_dir / ".docs-sync.json").read_text(encoding="utf-8"))
    assert set(manifest["written"]) == {"SUMMARY.md", "SPEC.md", "CASES.md", "TASKS.md"}


def test_sync_preserves_human_edits_and_allows_manual_export(tmp_path):
    state = _rich_state(tmp_path)
    docs_dir = tmp_path / "docs"
    sync_artifacts("t-edit", state, docs_dir=docs_dir)

    spec_path = docs_dir / "SPEC.md"
    edited = spec_path.read_text(encoding="utf-8") + "\n## 人工补充\n补充约束：禁止跨时区退款。\n"
    spec_path.write_text(edited, encoding="utf-8")

    # 需求变化后再次同步：人改过的 SPEC 保留，其余未改的文档跟随更新
    new_state = state | {"requirement": {**state["requirement"], "project_context": "订单退款系统 v2"}}
    res = sync_artifacts("t-edit", new_state, docs_dir=docs_dir)
    assert res["edited"] == ["SPEC.md"]
    assert spec_path.read_text(encoding="utf-8") == edited
    assert "订单退款系统 v2" in (docs_dir / "SUMMARY.md").read_text(encoding="utf-8")

    # 再次同步仍不覆盖
    sync_artifacts("t-edit", new_state, docs_dir=docs_dir)
    assert spec_path.read_text(encoding="utf-8") == edited

    # 删除后可以重新生成
    spec_path.unlink()
    sync_artifacts("t-edit", new_state, docs_dir=docs_dir)
    assert spec_path.is_file() and "人工补充" not in spec_path.read_text(encoding="utf-8")


def test_sync_preserves_preexisting_unmanaged_file(tmp_path):
    state = _rich_state(tmp_path)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "SUMMARY.md").write_text("# 手写摘要\n老板要看的一页\n", encoding="utf-8")
    res = sync_artifacts("t-pre", state, docs_dir=docs_dir)
    assert "SUMMARY.md" not in res["written"]
    assert (docs_dir / "SUMMARY.md").read_text(encoding="utf-8").startswith("# 手写摘要")


def test_handoff_context_reads_disk_docs(tmp_path):
    state = _rich_state(tmp_path)
    docs_dir = tmp_path / "docs"
    sync_artifacts("t-h", state, docs_dir=docs_dir)
    (docs_dir / "SPEC.md").write_text("## 人工修改后的 SPEC\n禁止使用浮点数计算金额。\n", encoding="utf-8")

    ctx = handoff_context(state, ("SPEC.md", "CASES.md"))
    assert "交付文档 handoff：SPEC.md" in ctx
    assert "禁止使用浮点数计算金额" in ctx
    assert "交付文档 handoff：CASES.md" in ctx
    # 未设置 artifact_dir / 文件缺失 → 空串（调用方走 state 兜底）
    assert handoff_context({}, ("SPEC.md",)) == ""
    assert handoff_context(state | {"artifact_dir": str(tmp_path / "nope")}, ("SPEC.md",)) == ""

    clipped = handoff_context(state, ("SPEC.md",), limit=10)
    assert "已截断" in clipped


@pytest.mark.asyncio
async def test_test_gen_node_receives_handoff_docs(tmp_path):
    state = _rich_state(tmp_path)
    sync_artifacts("t-h2", state, docs_dir=tmp_path / "docs")
    captured: dict[str, Any] = {}

    class Capturing(TestGenProvider):
        name = "capture_test_gen"

        async def generate(self, project_root, target_symbols, **kw):
            captured.update(kw)
            return {"session_id": "s", "test_cases": [], "run": {
                "passed": 0, "failed": 0, "skipped": 0}, "target_symbols": target_symbols}

    p = Providers(code_search=MockCodeSearch(), graph_render=MockCodeGraphRender(),
                  code_edit=MockCodeEdit(), test_gen=Capturing())
    node = make_test_gen_node(p)
    out = await node.async_version(state)
    assert out.get("last_error") is None
    handoff = captured.get("handoff") or ""
    assert "交付文档 handoff：SPEC.md" in handoff
    assert "交付文档 handoff：CASES.md" in handoff
    assert "退款单号 + 金额" in handoff
    assert "TC-001" in handoff


@pytest.mark.asyncio
async def test_code_gen_node_receives_spec_and_tasks_handoff(tmp_path):
    state = _rich_state(tmp_path)
    sync_artifacts("t-h3", state, docs_dir=tmp_path / "docs")
    captured: dict[str, Any] = {}

    class CaptureEdit(MockCodeEdit):
        async def generate(self, project_root, instruction, **kw):
            captured["instruction"] = instruction
            return await super().generate(project_root, instruction, **kw)

    p = Providers(code_search=MockCodeSearch(), graph_render=MockCodeGraphRender(),
                  code_edit=CaptureEdit(), test_gen=MockTestGen())
    node = make_code_gen_node(p)
    out = await node.async_version(state)
    assert out.get("last_error") is None, out.get("last_error")
    instruction = captured["instruction"]
    assert "SPEC / TASKS handoff" in instruction
    assert "退款单号 + 金额" in instruction
    assert "计划与任务清单（TASKS）" in instruction


def test_diagram_modes_mermaid_off_archify_fallback_and_cache(tmp_path):
    state = _rich_state(tmp_path)
    docs_dir = tmp_path / "a"
    res = sync_artifacts("t-m", state, docs_dir=docs_dir)
    assert res["diagram"]["mode"] == "mermaid"
    spec = (docs_dir / "SPEC.md").read_text(encoding="utf-8")
    assert "```mermaid" in spec and "flowchart TD" in spec

    # off：不嵌入图，注明关闭
    docs_off = tmp_path / "b"
    sync_artifacts("t-o", state | {"diagram_mode": "off"}, docs_dir=docs_off)
    spec_off = (docs_off / "SPEC.md").read_text(encoding="utf-8")
    assert "已关闭图示" in spec_off and "```mermaid" not in spec_off

    # archify 成功：调 ACP runner 一次，写真图文件；同指纹二次同步不重复调用
    docs_ok = tmp_path / "c"
    calls: list[int] = []

    def ok_runner(st, spec_text, out_dir, timeout):
        calls.append(1)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "design-diagram.html").write_text("<svg>design</svg>", encoding="utf-8")
        return "design-diagram.html"

    st_a = state | {"diagram_mode": "archify"}
    res1 = sync_artifacts("t-a", st_a, docs_dir=docs_ok, diagram_runner=ok_runner)
    assert res1["diagram"]["status"] == "ok" and len(calls) == 1
    assert "![设计图](diagrams/design-diagram.html)" in (docs_ok / "SPEC.md").read_text(encoding="utf-8")
    assert (docs_ok / "diagrams" / "design-diagram.html").is_file()
    sync_artifacts("t-a", st_a, docs_dir=docs_ok, diagram_runner=ok_runner)
    assert len(calls) == 1  # 相同指纹命中缓存

    # archify 失败：不抛异常，主文档照常写出并降级 Mermaid
    docs_fail = tmp_path / "d"

    def bad_runner(st, spec_text, out_dir, timeout):
        raise RuntimeError("archify skill not found")

    res2 = sync_artifacts("t-f", st_a, docs_dir=docs_fail, diagram_runner=bad_runner)
    assert res2["diagram"]["status"] == "fallback"
    assert res2["diagram"]["error"] and "archify skill not found" in res2["diagram"]["error"]
    spec_fail = (docs_fail / "SPEC.md").read_text(encoding="utf-8")
    assert "Archify 生成未完成" in spec_fail and "```mermaid" in spec_fail
    assert (docs_fail / "SUMMARY.md").is_file()


def test_archify_waits_until_design_ready_and_does_not_block(tmp_path):
    state = _rich_state(tmp_path) | {
        "requirement_confirmed": False, "logic_graph": None, "diagram_mode": "archify",
    }
    called: list[int] = []

    def runner(st, spec_text, out_dir, timeout):
        called.append(1)
        (out_dir).mkdir(parents=True, exist_ok=True)
        (out_dir / "design-diagram.svg").write_text("<svg/>", encoding="utf-8")
        return "design-diagram.svg"

    res = sync_artifacts("t-p", state, docs_dir=tmp_path / "p", diagram_runner=runner)
    assert res["diagram"]["status"] == "pending" and called == []
    assert (tmp_path / "p" / "SPEC.md").is_file()


# ═══════════════════════════════════════════════════════════════════
# Web：会话偏好 + 文档导出
# ═══════════════════════════════════════════════════════════════════

def test_create_session_artifact_prefs_and_invalid_diagram_mode(tmp_path):
    with TestClient(app) as client:
        tid = f"w-art-{uuid.uuid4().hex[:8]}"
        r = client.post("/api/sessions", json={
            "thread_id": tid,
            "artifacts_auto": False,
            "diagram_mode": "archify",
        })
        assert r.status_code == 200, r.text
        vals = client.get(f"/api/sessions/{tid}").json()["values"]
        assert vals["artifacts_auto"] is False
        assert vals["diagram_mode"] == "archify"
        assert vals["artifact_dir"].endswith(tid)

        bad = client.post("/api/sessions", json={
            "thread_id": f"w-bad-{uuid.uuid4().hex[:6]}", "diagram_mode": "sketch",
        })
        assert bad.status_code == 400 and "diagram_mode" in bad.json()["detail"]


def test_export_doc_endpoints_and_bundle_zip(tmp_path):
    tid = f"w-exp-{uuid.uuid4().hex[:8]}"
    graph = build_graph_with_providers()
    cfg = _config(thread_id=tid)
    state = _rich_state(tmp_path)
    state["artifact_dir"] = str(tmp_path / "docs-web")
    # 先建 thread 再覆盖 state，确保 get_state 能读到（同一 checkpointer）
    with TestClient(app) as client:
        r = client.post("/api/sessions", json={"thread_id": tid, "artifacts_auto": False})
        assert r.status_code == 200
        graph.update_state(cfg, state)

        # 自动同步关闭也不拦截显式导出：导出时生成文档
        for fmt, name in (("summary", "交付摘要"), ("spec", "设计方案（SPEC）"),
                          ("cases", "测试用例（CASES）"), ("tasks", "计划与任务清单（TASKS）")):
            resp = client.get(f"/api/sessions/{tid}/export?format={fmt}")
            assert resp.status_code == 200, resp.text
            assert name in resp.text
            assert "attachment" in resp.headers.get("content-disposition", "")

        # 交付文档预览端点：返回四份正文（显式查看时生成，仍保留人改过的文档）
        dresp = client.get(f"/api/sessions/{tid}/docs")
        assert dresp.status_code == 200, dresp.text
        body = dresp.json()
        assert [d["key"] for d in body["docs"]] == ["summary", "spec", "cases", "tasks"]
        assert all(d["exists"] and d["content"] for d in body["docs"])
        assert "交付摘要" in body["docs"][0]["content"]
        assert client.get("/api/sessions/no-such-thread/docs").status_code == 404

        # 文档包 zip 含四份文档 + 可选图示目录
        (state["artifact_dir"] and Path(state["artifact_dir"]) / "diagrams").mkdir(parents=True, exist_ok=True)
        (Path(state["artifact_dir"]) / "diagrams" / "design.html").write_text("<svg/>", encoding="utf-8")
        zresp = client.get(f"/api/sessions/{tid}/export?format=docs")
        assert zresp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zresp.content)) as zf:
            names = set(zf.namelist())
        assert {"SUMMARY.md", "SPEC.md", "CASES.md", "TASKS.md"} <= names
        assert "diagrams/design.html" in names
