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


def test_import_cases_csv_merge_and_json_replace(tmp_path):
    import json as _json

    with TestClient(app) as client:
        tid, _state = _setup_done_session(client, tmp_path)
        graph = build_graph_with_providers()
        cfg = _config(thread_id=tid)

        # 合并导入 CSV：TC-001 更新（保留采纳） + 新行追加为人工用例
        csv_text = (
            "标识,层级,优先级,类型,标题,所属模块,前置条件,步骤,预期结果,数据要求,设计依据,来源\n"
            'TC-001,功能,P0,正向,已采纳的场景（已修订）,mod,登录,1. do,ok,,功能,AI\n'
            ',,P1,反向,新增的导入场景,mod,登录,1. new,new-ok,,边界,人工\n'
        ).encode("utf-8-sig")
        r = client.post(
            f"/api/sessions/{tid}/cases/import",
            files={"file": ("cases.csv", csv_text, "text/csv")},
            data={"replace": "false"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["updated"] == 1 and body["added"] == 1 and body["skipped"] == 0
        cases = body["report"]["test_cases"]
        assert [c["case_id"] for c in cases[:2]] == ["TC-001", "TC-002"]
        assert cases[0]["title"] == "已采纳的场景（已修订）"
        assert cases[2]["title"] == "新增的导入场景" and cases[2]["origin"] == "manual"
        assert body["adopted_cases"] == ["TC-001"]
        vals = graph.get_state(cfg).values
        assert "TC-001" in (vals.get("adopted_cases") or [])
        assert any(c.get("title") == "新增的导入场景" for c in (vals.get("manual_cases") or []))

        # 整份会话 JSON 导出可直接回灌：改标题后用 replace 替换全部
        exported = client.get(f"/api/sessions/{tid}/export?format=json").json()
        exported["test_report"]["test_cases"] = [
            {**exported["test_report"]["test_cases"][1], "title": "替换后唯一场景"}
        ]
        r2 = client.post(
            f"/api/sessions/{tid}/cases/import",
            files={"file": ("export.json", _json.dumps(exported, ensure_ascii=False).encode(),
                            "application/json")},
            data={"replace": "true"},
        )
        assert r2.status_code == 200, r2.text
        b2 = r2.json()
        assert b2["replaced"] is True
        assert [c["case_id"] for c in b2["report"]["test_cases"]] == ["TC-002"]
        assert b2["report"]["test_cases"][0]["title"] == "替换后唯一场景"
        assert b2["adopted_cases"] == []  # 旧采纳 TC-001 已随替换移除
        assert graph.get_state(cfg).values.get("adopted_cases") == []

        # 不支持的格式 / 空内容
        bad = client.post(
            f"/api/sessions/{tid}/cases/import",
            files={"file": ("x.txt", b"abc", "text/plain")},
        )
        assert bad.status_code == 415


def test_import_markdown_roundtrip_table_and_ai_fallback(tmp_path, monkeypatch):
    with TestClient(app) as client:
        tid, _state = _setup_done_session(client, tmp_path)

        # 1) 导出的 CASES.md 改标题 + 追加一个新块 → 合并导入
        md = client.get(f"/api/sessions/{tid}/export?format=cases").text
        md = md.replace("### TC-002 · 未采纳的场景", "### TC-002 · 未采纳的场景（MD 改）")
        md += (
            "\n### TC-020 · Markdown 新增场景\n\n"
            "- 优先级：P1 ｜ 类型：正向 ｜ 层级：functional ｜ 来源：人工 ｜ 回归：否\n"
            "- 前置条件：无\n"
            "- 输入 / 步骤：\n  1. 打开页面\n  2. 点击提交\n"
            "- 预期结果：提交成功\n"
            "- 数据要求：\n- 设计依据：功能:Markdown\n"
        )
        r = client.post(
            f"/api/sessions/{tid}/cases/import",
            files={"file": ("CASES.md", md.encode("utf-8"), "text/markdown")},
            data={"replace": "false"},
        )
        assert r.status_code == 200, r.text
        b = r.json()
        # 两条已有行都按编号回写（TC-001 未变、TC-002 改标题）+ 新增 TC-020
        assert b["updated"] == 2 and b["added"] == 1 and b["skipped"] == 0
        cases = {c["case_id"]: c for c in b["report"]["test_cases"]}
        assert cases["TC-002"]["title"] == "未采纳的场景（MD 改）"
        assert cases["TC-002"]["origin"] == "manual"  # 改过的 AI 用例标人工修订
        assert cases["TC-020"]["steps"] == "1. 打开页面\n2. 点击提交"
        assert cases["TC-020"]["origin"] == "manual"
        assert b["adopted_cases"] == ["TC-001"]
        vals = build_graph_with_providers().get_state(_config(thread_id=tid)).values
        assert any(c["case_id"] == "TC-020" for c in (vals.get("manual_cases") or []))

        # 2) Markdown 表格（前端导出 MD / 汇总报告形态）→ 替换导入
        table = (
            "| 标识 | 层级 | 优先级 | 类型 | 标题 | 所属模块 | 前置 | 步骤 | 预期 | 依据 | 来源 |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|\n"
            "| TC-101 | 功能 | P0 | 正向 | 表格场景 | mod | 无 | 1. x | ok | 功能 | 人工 |\n"
        )
        r2 = client.post(
            f"/api/sessions/{tid}/cases/import",
            files={"file": ("cases.md", table.encode("utf-8"), "text/markdown")},
            data={"replace": "true"},
        )
        assert r2.status_code == 200, r2.text
        b2 = r2.json()
        assert [c["case_id"] for c in b2["report"]["test_cases"]] == ["TC-101"]
        assert b2["report"]["test_cases"][0]["target"] == "mod"
        assert b2["report"]["test_cases"][0]["tier"] == "functional"
        assert b2["adopted_cases"] == []

        # 3) 无法确定解析的自由格式 Markdown → AI 提取兜底（注入假实现）
        async def fake_extract(text):
            return ([{"case_id": "TC-900", "title": "AI 解析出的场景", "steps": "1. go",
                      "expected": "ok", "priority": "P1", "case_type": "正向",
                      "tier": "functional", "target": "通用"}], True)

        monkeypatch.setattr("devflow.case_extract.extract_cases", fake_extract)
        r3 = client.post(
            f"/api/sessions/{tid}/cases/import",
            files={"file": ("free.md", "# 自由描述\n随便写的场景".encode(), "text/markdown")},
            data={"replace": "true"},
        )
        assert r3.status_code == 200, r3.text
        assert [c["case_id"] for c in r3.json()["report"]["test_cases"]] == ["TC-900"]
