"""用例模板提取（文本 → 结构化表格 → 勾选入库/归纳清单）测试。

验证：
  1. 模块层：extract_cases 整理规则（枚举归一 / 空壳丢弃 / 标题兜底 / mock 不当结果）
  2. API 层：/api/case-library/extract（文本与文件两路、错误语义）
  3. API 层：/api/case-library/register（编号补齐 + origin=manual + 来源标签）
  4. API 层：/api/library/distill 直通用例（无需先登记入库）
"""
from __future__ import annotations

import asyncio
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient

from devflow import case_library as cl
from devflow.checklist.models import DistillOutput


# ═══════════════════════════════════════════════════════════════════
# 1. 模块层：extract_cases 整理规则
# ═══════════════════════════════════════════════════════════════════


def _fake_invoke(payload: dict[str, Any], *, mock: bool = False):
    async def fake(system_prompt, user_prompt, **kwargs):
        # 与真实 invoke_json 同款约定：把 mock 标志写进调用方传入的 meta dict
        # （meta 初始为空 dict，`or {}` 会新建对象导致标志丢失——必须原位改）
        meta = kwargs.get("meta")
        if mock and meta is not None:
            meta["mock"] = True
        return payload

    return fake


class TestExtractCases:
    def test_normalizes_and_drops_hollow(self, monkeypatch):
        import devflow.case_extract as ce

        monkeypatch.setattr(
            f"{ce.__name__}.invoke_json",
            _fake_invoke({"cases": [
                {"title": "全额退款成功", "steps": "1. 发起退款", "expected": "已退款",
                 "priority": "P0", "tier": "功能", "case_type": "正向"},
                {"steps": "", "expected": ""},                       # 空壳 → 丢弃
                {"steps": "仅步骤没有标题", "expected": "x"},        # 标题兜底自步骤
                {"title": "坏枚举", "tier": "ui", "priority": "高"},
            ]}),
        )
        cases, ok = asyncio.run(ce.extract_cases("原文"))
        assert ok is True
        assert len(cases) == 3
        assert cases[0]["tier"] == "functional"  # 中文层级归一
        assert cases[1]["title"] == "仅步骤没有标题"
        assert cases[2]["tier"] == "functional" and cases[2]["priority"] == "P1"

    def test_mock_fallback_is_not_a_result(self, monkeypatch):
        """mock 兜底编造的用例不能当用户的解析结果：ok=False 交由端点转错误。"""
        import devflow.case_extract as ce

        monkeypatch.setattr(
            f"{ce.__name__}.invoke_json",
            _fake_invoke({"cases": [{"title": "mock 编造"}]}, mock=True),
        )
        cases, ok = asyncio.run(ce.extract_cases("原文"))
        assert (cases, ok) == ([], False)

    def test_empty_cases_is_legal(self, monkeypatch):
        """输入里没有用例是合法语义（allow_hollow_result），不是解析失败。"""
        import devflow.case_extract as ce

        monkeypatch.setattr(f"{ce.__name__}.invoke_json", _fake_invoke({"cases": []}))
        cases, ok = asyncio.run(ce.extract_cases("这是一段没有用例的说明文字"))
        assert (cases, ok) == ([], True)


# ═══════════════════════════════════════════════════════════════════
# 2-4. API 层
# ═══════════════════════════════════════════════════════════════════


@pytest.fixture()
def client(monkeypatch, tmp_path) -> Iterator[TestClient]:
    monkeypatch.setenv("DEVFLOW_CASE_LIBRARY_ROOT", str(tmp_path / "cl"))
    monkeypatch.setenv("DEVFLOW_CHECKLIST_ROOT", str(tmp_path / "lib"))
    from web import server as ws

    ws._buses.clear()
    ws._tid_locks.clear()
    with TestClient(ws.app) as c:  # with 触发 startup（tmp runs 目录为空，无续跑）
        yield c
    ws._buses.clear()
    ws._tid_locks.clear()


def _patch_extract(monkeypatch, cases: list[dict[str, Any]] | None, ok: bool = True) -> None:
    async def fake(text):
        return (cases, ok)

    monkeypatch.setattr("devflow.case_extract.extract_cases", fake)


class TestExtractEndpoint:
    def test_extract_from_text(self, client, monkeypatch):
        _patch_extract(monkeypatch, [{"title": "全额退款成功", "steps": "发起退款",
                                      "expected": "已退款", "priority": "P0"}])
        r = client.post("/api/case-library/extract", data={"text": "1. 全额退款成功…"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["count"] == 1 and body["cases"][0]["title"] == "全额退款成功"

    def test_extract_from_md_file(self, client, monkeypatch, tmp_path):
        _patch_extract(monkeypatch, [{"title": "文件用例", "steps": "s", "expected": "e"}])
        md = tmp_path / "cases.md"
        md.write_text("# 我的用例\n- 全额退款成功", encoding="utf-8")
        with open(md, "rb") as fh:
            r = client.post("/api/case-library/extract",
                            files={"file": ("cases.md", fh, "text/markdown")})
        assert r.status_code == 200, r.text
        assert r.json()["cases"][0]["title"] == "文件用例"

    def test_extract_rejects_bad_suffix_and_empty(self, client, monkeypatch):
        _patch_extract(monkeypatch, [{"title": "x"}])
        r = client.post("/api/case-library/extract",
                        files={"file": ("x.csv", b"a,b", "text/csv")})
        assert r.status_code == 415
        r = client.post("/api/case-library/extract", data={"text": "   "})
        assert r.status_code == 400

    def test_extract_no_cases_and_ai_unavailable(self, client, monkeypatch):
        _patch_extract(monkeypatch, [])  # LLM 成功但没解析出用例 → 422
        r = client.post("/api/case-library/extract", data={"text": "说明文字"})
        assert r.status_code == 422
        _patch_extract(monkeypatch, [], ok=False)  # mock 兜底 → 502（不展示编造数据）
        r = client.post("/api/case-library/extract", data={"text": "说明文字"})
        assert r.status_code == 502


class TestRegisterEndpoint:
    def test_register_assigns_ids_and_manual_origin(self, client, monkeypatch):
        _patch_extract(monkeypatch, [
            {"title": "全额退款成功", "steps": "发起退款", "expected": "已退款"},
            {"case_id": "USER-7", "title": "超额退款被拒", "steps": "超额退款", "expected": "拒绝"},
        ])
        extracted = client.post("/api/case-library/extract", data={"text": "原文"}).json()["cases"]

        r = client.post("/api/case-library/register", json={
            "thread_label": "我的用例集", "cases": extracted,
        })
        assert r.status_code == 200, r.text
        assert r.json()["registered"] == 2

        recs = {c["case_id"]: c for c in cl.list_cases()}
        assert set(recs) == {"IMP-001", "USER-7"}  # 缺编号补齐，已有编号保留
        assert recs["IMP-001"]["origin"] == "manual"
        assert recs["IMP-001"]["thread_id"] == "我的用例集"

    def test_register_default_label_and_empty_guard(self, client):
        r = client.post("/api/case-library/register", json={
            "cases": [{"title": "t", "steps": "s", "expected": "e"}]})
        assert r.status_code == 200
        assert client.get("/api/case-library").json()["threads"][0]["thread_id"].startswith("extracted-")
        r = client.post("/api/case-library/register", json={"cases": [{"steps": "无标题"}]})
        assert r.status_code == 400


class TestDistillFromDirectCases:
    def test_distill_uses_cases_without_library(self, client, monkeypatch, tmp_path):
        async def fake(cases, business, existing_scenario, existing_checklist):
            assert len(cases) == 1 and cases[0]["title"] == "全额退款成功"
            return DistillOutput.model_validate({
                "scenario": {"name": "退款业务", "description": "退款需求路由到此",
                             "keywords": ["退款"], "usage": "退款流程测试"},
                "sections": [{"category": "正向",
                              "items": [{"priority": "P0", "text": "全额退款成功且状态流转"}]}],
            })

        monkeypatch.setattr("devflow.checklist.distill.distill_from_cases", fake)

        from web.server import LibraryCommitBody, LibraryDistillBody, library_commit, library_distill

        prev = asyncio.run(library_distill(LibraryDistillBody(
            business={"rel_dir": "refund", "name": "退款业务"},
            cases=[{"title": "全额退款成功", "steps": "发起退款", "expected": "已退款"}],
        )))
        assert prev["mode"] == "create"
        assert prev["case_count"] == 1
        assert "## 正向" in prev["checklist_md"]
        # 直通归纳的溯源不丢：sources 记 extract
        assert "extract" in prev["checklist_md"]

        library_commit(LibraryCommitBody(
            rel_dir=prev["rel_dir"], scenario_md=prev["scenario_md"],
            checklist_md=prev["checklist_md"],
        ))
        assert (tmp_path / "lib" / "refund" / "checklist.md").is_file()

    def test_distill_still_requires_selections_or_cases(self, client):
        from fastapi import HTTPException

        from web.server import LibraryDistillBody, library_distill

        with pytest.raises(HTTPException) as ei:
            asyncio.run(library_distill(LibraryDistillBody(business=None)))
        assert ei.value.status_code == 400
