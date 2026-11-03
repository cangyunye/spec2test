"""doc_intake.intake_corpus 单元测试：web / CLI / auto_run 三入口共用的摄入编排。

验证契约：agent 优先与回退、预算回落、本地 manifest/single 分叉、通知结构、
需求合并与来源标记、无消息也能分章抽取（manifest 分支前移）。
LLM 调用全部 monkeypatch（conftest hermetic 约定）；agent 桩打在
devflow.doc_intake 命名空间（符号已 from-import 到此）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from devflow.doc_intake import intake_corpus

REQ_MD = "# 需求\n\n## 登录\n密码 8~20 位。\n"

OPENAPI = {
    "openapi": "3.0.0", "info": {"title": "订单接口"},
    "paths": {
        "/api/login": {"post": {"summary": "登录", "responses": {"200": {"description": "ok"}}}},
    },
}


def _write_docs(tmp_path: Path) -> Path:
    d = tmp_path / "docs"
    d.mkdir()
    (d / "需求.md").write_text(REQ_MD, encoding="utf-8")
    (d / "api.json").write_text(json.dumps(OPENAPI, ensure_ascii=False), encoding="utf-8")
    return d


class TestLocalManifest:
    def test_files_classified_and_manifest_built(self, tmp_path):
        d = _write_docs(tmp_path)
        r = intake_corpus([str(d / "需求.md"), str(d / "api.json")], root=tmp_path / "idx")
        assert r.mode == "manifest"
        assert r.provider == "local"
        assert r.doc_manifest is not None and len(r.doc_manifest["docs"]) == 2
        assert r.extract_now is False  # 需求字段留给澄清阶段分章抽取
        assert r.feed_text.startswith("（已载入需求文档集")
        assert r.error == ""

    def test_directory_expanded_with_notice(self, tmp_path):
        d = _write_docs(tmp_path)
        (d / "图.png").write_bytes(b"\x89PNG")
        r = intake_corpus([str(d)], root=tmp_path / "idx")
        assert r.mode == "manifest"
        assert r.expanded and len(r.files) == 2  # png 被白名单过滤
        assert any("已展开目录" in n["text"] for n in r.notices)

    def test_all_paths_missing_error_with_hint(self, tmp_path):
        r = intake_corpus(["/no/such/a.md", "/no/such/b.md"], root=tmp_path / "idx")
        assert r.mode == "none"
        assert r.error and "引号" in r.error
        assert any("未找到已忽略" in n["text"] for n in r.notices)

    @pytest.mark.skipif(os.name == "nt", reason="仅验证非 Windows 服务上的跨系统提示")
    def test_windows_path_on_posix_hint(self, tmp_path):
        r = intake_corpus([r"D:\docs\需求.md"], root=tmp_path / "idx")
        assert r.mode == "none"
        assert any("非 Windows 系统" in n["text"] for n in r.notices)

    def test_web_without_allow_single_never_direct_feeds(self, tmp_path):
        """allow_single=False（web）：小额单文档也建 manifest，不原文直喂。"""
        d = _write_docs(tmp_path)
        r = intake_corpus([str(d / "需求.md")], root=tmp_path / "idx", allow_single=False)
        assert r.mode == "manifest" and r.doc_manifest is not None


class TestSingleMode:
    def test_small_single_doc_direct_feed(self, tmp_path):
        d = _write_docs(tmp_path)
        r = intake_corpus(
            [str(d / "需求.md")], root=tmp_path / "idx",
            allow_single=True, min_chars=10_000,
        )
        assert r.mode == "single"
        assert r.doc_manifest is None
        assert r.feed_text.startswith("# 需求")
        assert r.doc_text == r.feed_text

    def test_large_or_multi_doc_still_manifest(self, tmp_path):
        d = _write_docs(tmp_path)
        r = intake_corpus(
            [str(d / "需求.md"), str(d / "api.json")], root=tmp_path / "idx",
            allow_single=True, min_chars=10_000,
        )
        assert r.mode == "manifest"  # 多文档走目录，即使总体积小


class TestAgentMode:
    def _payload(self) -> dict:
        return {
            "req_type": "new_feature",
            "project_context": "V网通话查询接口改造",
            "target_modules": ["queryServNumberVnetVoiceUsage"],
            "io_constraints": {"input": "servNumber 必填", "output": "usageList 数组"},
            "edge_cases": ["号码不存在返回空列表"],
            "acceptance_criteria": ["与计费话单一致"],
            "apis": [{"method": "post", "path": "/x", "summary": "查询"}],
            "models": [{"name": "VnetUsage", "fields": ["servNumber"]}],
            "files": [{"path": "/docs/接口.md", "summary": "接口协议"}],
        }

    def test_agent_prefills_requirement_and_sources(self, tmp_path, monkeypatch):
        from devflow.config import settings

        d = _write_docs(tmp_path)
        monkeypatch.setattr(settings, "DOC_ANALYZE_PROVIDER", "opencode")
        calls: dict = {}

        async def fake_analyze(paths, provider=None):
            calls["paths"] = paths
            return self._payload()

        monkeypatch.setattr("devflow.doc_intake.analyze_docs", fake_analyze)
        r = intake_corpus([str(d / "api.json")], root=tmp_path / "idx")
        assert r.mode == "agent" and r.provider == "opencode"
        assert r.extract_now is True
        assert r.requirement["io_constraints"]["input"] == "servNumber 必填"
        assert r.requirement_sources["io_constraints.input"] == "doc"  # sub 拆点路径
        assert r.requirement_sources["acceptance_criteria"] == "doc"
        assert r.doc_manifest["mode"] == "agent"
        assert r.corpus_chars > 0
        assert any("读取并分析" in n["text"] for n in r.notices)
        assert calls["paths"] == [str(d / "api.json")]

    def test_agent_merges_over_existing_requirement(self, tmp_path, monkeypatch):
        from devflow.config import settings

        d = _write_docs(tmp_path)
        monkeypatch.setattr(settings, "DOC_ANALYZE_PROVIDER", "opencode")

        async def fake_analyze(paths, provider=None):
            return self._payload()

        monkeypatch.setattr("devflow.doc_intake.analyze_docs", fake_analyze)
        base = {"project_context": "已有背景", "acceptance_criteria": ["已有验收"]}
        r = intake_corpus(
            [str(d / "api.json")], root=tmp_path / "idx",
            requirement=base, requirement_sources={"project_context": "user"},
        )
        assert r.requirement["project_context"] == "V网通话查询接口改造"  # agent 预填压过旧值
        assert r.requirement["acceptance_criteria"] == ["与计费话单一致"]

    def test_agent_failure_falls_back_to_local(self, tmp_path, monkeypatch):
        from devflow.config import settings

        d = _write_docs(tmp_path)
        monkeypatch.setattr(settings, "DOC_ANALYZE_PROVIDER", "pi")

        async def boom(paths, provider=None):
            raise RuntimeError("pi 未登录")

        monkeypatch.setattr("devflow.doc_intake.analyze_docs", boom)
        r = intake_corpus([str(d / "需求.md")], root=tmp_path / "idx")
        assert r.mode == "manifest" and r.doc_manifest is not None
        assert any("已回退本地解析" in n["text"] for n in r.notices)

    def test_over_budget_falls_back_without_calling_agent(self, tmp_path, monkeypatch):
        from devflow.config import settings

        d = tmp_path / "big"
        d.mkdir()
        (d / "需求.md").write_text(REQ_MD + "补充。" * 200, encoding="utf-8")
        monkeypatch.setattr(settings, "DOC_ANALYZE_PROVIDER", "opencode")
        monkeypatch.setattr(settings, "DOC_ANALYZE_MAX_CORPUS_CHARS", 50)
        called: dict = {}

        async def fake_analyze(paths, provider=None):
            called["ran"] = True
            return {}

        monkeypatch.setattr("devflow.doc_intake.analyze_docs", fake_analyze)
        r = intake_corpus([str(d / "需求.md")], root=tmp_path / "idx")
        assert r.mode == "manifest"  # 回落本地 manifest
        assert called == {}  # agent 未被调用
        assert any("超出 agent 分析预算" in n["text"] for n in r.notices)


class TestClarifyExtractWithoutMessages:
    """manifest 分支前移：web 显式载入后可能没有任何用户消息，分章抽取照常触发。"""

    @pytest.mark.asyncio
    async def test_extracts_without_any_user_message(self, tmp_path, monkeypatch):
        from devflow.nodes.clarify import clarify_extract_async

        d = _write_docs(tmp_path)
        r = intake_corpus([str(d / "需求.md")], root=tmp_path / "idx")
        calls: list = []

        async def fake_json(**kwargs):
            calls.append(kwargs)
            return {"acceptance_criteria": ["密码 8~20 位"]}

        monkeypatch.setattr("devflow.nodes.clarify.invoke_json", fake_json)
        out = await clarify_extract_async({
            "messages": [],  # 无任何用户消息（纯路径载入，零占位消息）
            "requirement": {},
            "doc_manifest": r.doc_manifest,
        })
        assert calls  # 分章抽取发生了
        assert out["requirement"]["acceptance_criteria"] == ["密码 8~20 位"]
        assert out["doc_index_extracted"] is True
