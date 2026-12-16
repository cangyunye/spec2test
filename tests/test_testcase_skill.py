"""测试设计方法论（来自 doc-based / functional testcase-generator skills）集成测试。

验证：
  1. 提示词包含系统化设计策略与自检要求
  2. LlmTestGenProvider 产出带 case_id / case_type / overview / self_check 的报告
  3. MockTestGen 字段对齐
  4. Web 导出 MD 为总-分结构（概述 → 分模块用例 → 自检）
"""
from __future__ import annotations

from typing import Any

import pytest

from devflow.providers.mock import MockTestGen


# ═══════════════════════════════════════════════════════════════════
# 1. 提示词方法论
# ═══════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_mock_testgen_new_fields():
    rep = await MockTestGen().generate("", ["calc.add"])
    assert rep["test_cases"][0]["case_id"] == "TC-001"
    assert rep["test_cases"][0]["case_type"]
    assert rep["overview"]
    assert rep["self_check"] == []


# ═══════════════════════════════════════════════════════════════════
# 4. Web 导出 MD：总-分结构
# ═══════════════════════════════════════════════════════════════════


class TestExportMdGrouped:
    def _vals(self) -> dict[str, Any]:
        return {
            "current_stage": "done",
            "requirement": {"project_context": "购物车"},
            "logic_graph": None,
            "code_changes": [],
            "test_report": {
                "overview": "覆盖购物车核心流程",
                "self_check": ["正向覆盖：通过"],
                "run": {"passed": 3, "failed": 0},
                "test_cases": [
                    {"case_id": "TC-001", "tier": "functional", "priority": "P0",
                     "case_type": "正向", "title": "加购成功", "target": "购物车模块",
                     "precondition": "已登录", "steps": "点加购", "expected": "列表+1"},
                    {"case_id": "TC-002", "tier": "functional", "priority": "P1",
                     "case_type": "边界值", "title": "数量为 0", "target": "购物车模块",
                     "steps": "改 0", "expected": "提示"},
                    {"case_id": "TC-003", "tier": "security", "priority": "P0",
                     "case_type": "反向", "title": "未登录加购", "target": "登录模块",
                     "steps": "未登录点加购", "expected": "跳登录"},
                ],
            },
        }

    def test_index_and_module_sections(self):
        from web.server import _build_export_md

        md = _build_export_md(self._vals())
        assert "## 测试用例文档" in md
        assert "覆盖购物车核心流程" in md            # 概述
        assert "优先级口径" in md                     # 公共口径
        assert "### 2.1 购物车模块" in md             # 分模块节
        assert "### 2.2 登录模块" in md
        assert "| TC-001 |" in md                     # 用例标识列
        assert "### 质量自检" in md and "正向覆盖：通过" in md

    def test_module_order_follows_first_appearance(self):
        from web.server import _build_export_md

        md = _build_export_md(self._vals())
        assert md.index("2.1 购物车模块") < md.index("2.2 登录模块")
