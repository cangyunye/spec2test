"""跳过制图（skip_graph）分支测试。

验证：
  1. 节点层：graph_type_select 接受 {"decision": "skip"} → skip_graph=True 且不设
     graph_type；interrupt 载荷带 can_skip（仅需求模式 true / 代码模式 false）；
     已跳过或已选种类的重入直接放行不再打断
  2. 路由层：_route_after_graph_type_select 按有无项目代码分流，代码模式强制回制图
  3. 回退清理：skip_graph 随 graph_type_select 锚点一并清空（改需求重跑会重新询问）
  4. 整图 E2E（Mock）：无代码 → 需求确认 → 跳过制图 → 清单路由 → 终审验收；
     全程无 logic_graph / graph_type，测试用例仍正常设计
"""
from __future__ import annotations

import uuid
from typing import Any

from langgraph.types import Command

from devflow.orchestrator import (
    _route_after_graph_type_select,
    build_graph_with_providers,
    initial_state,
)
from devflow.providers import (
    MockCodeEdit,
    MockCodeGraphRender,
    MockCodeSearch,
    MockTestGen,
    Providers,
)
from devflow.schemas import empty_requirement
from devflow.timetravel import CLEAR_VALUES, downstream_fields


# ═══════════════════════════════════════════════════════════════════
# 辅助（与 test_requirement_only_mode 同款）
# ═══════════════════════════════════════════════════════════════════


def _mock_providers() -> Providers:
    return Providers(
        code_search=MockCodeSearch(),
        graph_render=MockCodeGraphRender(),
        code_edit=MockCodeEdit(),
        test_gen=MockTestGen(),
    )


def _requirement_only_requirement() -> dict[str, Any]:
    req = empty_requirement()
    req.update({
        "req_type": "new_feature",
        "project_context": "电商 App 的购物车模块（未提供代码仓库）",
        "existing_code_accessible": False,
        "io_constraints": {"input": "加入购物车", "output": "购物车列表与总价"},
        "edge_cases": ["数量为 0"],
        "acceptance_criteria": ["总价计算正确"],
    })
    return req


def _requirement_only_state() -> dict[str, Any]:
    state = initial_state()
    state["requirement"] = _requirement_only_requirement()
    return state


def _code_mode_requirement() -> dict[str, Any]:
    req = _requirement_only_requirement()
    req.update({
        "existing_code_accessible": True,
        "project_root": "/workspace/cart",
        "target_modules": ["cart/service.py"],
    })
    return req


def _graph():
    return build_graph_with_providers(_mock_providers())


def _config(tid: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": tid}}


def _drain(graph, config, resume: Any) -> Any:
    """恢复门禁并跑完本轮，返回结束时的 snapshot。"""
    list(graph.stream(Command(resume=resume), config, stream_mode="updates"))
    return graph.get_state(config)


# ═══════════════════════════════════════════════════════════════════
# 1. 路由：_route_after_graph_type_select
# ═══════════════════════════════════════════════════════════════════


class TestRouteAfterGraphTypeSelect:
    def test_skip_without_code(self):
        s = {"skip_graph": True, "requirement": {"existing_code_accessible": False}}
        assert _route_after_graph_type_select(s) == "skip_to_design"

    def test_skip_with_code_forced_back_to_generate(self):
        """代码模式没有图下游无法推进：即便 skip_graph 残留也强制回制图。"""
        s = {"skip_graph": True, "requirement": {"project_root": "/w"}}
        assert _route_after_graph_type_select(s) == "generate"

    def test_no_skip_generates(self):
        assert _route_after_graph_type_select({"skip_graph": False, "requirement": {}}) == "generate"
        assert _route_after_graph_type_select({}) == "generate"


# ═══════════════════════════════════════════════════════════════════
# 2. 回退清理：skip_graph 属于 graph_type_select 产出
# ═══════════════════════════════════════════════════════════════════


class TestTimetravelClearsSkip:
    def test_skip_graph_in_downstream_of_requirement_review(self):
        fields = downstream_fields("requirement_review")
        assert "skip_graph" in fields
        assert "graph_type" in fields

    def test_skip_graph_kept_when_anchored_at_graph_type_select(self):
        """锚点自身产出必须保留（graph_type_select 重跑前不丢已选跳过）。"""
        assert "skip_graph" not in downstream_fields("graph_type_select")

    def test_clear_value_is_false(self):
        assert CLEAR_VALUES["skip_graph"] is False


# ═══════════════════════════════════════════════════════════════════
# 3. 整图 E2E（Mock）：仅需求模式跳过制图全流程
# ═══════════════════════════════════════════════════════════════════


class TestE2ESkipGraph:
    def test_skip_reaches_review_without_graph(self):
        graph = _graph()
        tid = f"tskip-{uuid.uuid4().hex[:8]}"
        config = _config(tid)

        # 启动 → 停在需求确认门
        list(graph.stream(_requirement_only_state(), config, stream_mode="updates"))
        snap = graph.get_state(config)
        assert "requirement_review" in (snap.next or [])

        # 确认需求 → 停在图种类门（载荷 can_skip=True，仅需求模式）
        snap = _drain(graph, config, "confirm")
        assert "graph_type_select" in (snap.next or [])
        interrupts = [t.interrupts for t in (snap.tasks or ()) if getattr(t, "interrupts", None)]
        payload = interrupts[0][0].value if interrupts else {}
        assert payload.get("can_skip") is True

        # 跳过制图 → 直达清单路由门（不再有 graph_generate / graph_review）
        snap = _drain(graph, config, {"decision": "skip"})
        assert "checklist_route_gate" in (snap.next or []), f"实际 next={snap.next}"

        # 清单门跳过 → 终审验收
        snap = _drain(graph, config, {"decision": "skip"})
        assert "review" in (snap.next or [])

        vals = snap.values
        assert vals.get("skip_graph") is True
        assert vals.get("logic_graph") is None, "跳过制图后不应有逻辑图"
        assert vals.get("graph_type") is None, "跳过制图不应选定图种类"
        report = vals.get("test_report") or {}
        assert report.get("test_cases"), "跳过制图仍应正常设计测试用例"

    def test_code_mode_skip_decision_degrades_to_graph_generation(self):
        """代码模式即使传来 skip 决策也安全回退为默认种类制图（节点+路由双守卫）。"""
        graph = _graph()
        tid = f"tskipc-{uuid.uuid4().hex[:8]}"
        config = _config(tid)
        state = initial_state()
        state["requirement"] = _code_mode_requirement()

        list(graph.stream(state, config, stream_mode="updates"))
        snap = _drain(graph, config, "confirm")
        assert "graph_type_select" in (snap.next or [])
        interrupts = [t.interrupts for t in (snap.tasks or ()) if getattr(t, "interrupts", None)]
        payload = interrupts[0][0].value if interrupts else {}
        assert payload.get("can_skip") is False, "代码模式不下发跳过选项"

        snap = _drain(graph, config, {"decision": "skip"})
        # 守卫生效：走正常制图路径（图种类回退默认 flowchart），停在制图门禁
        assert "graph_review" in (snap.next or []), f"实际 next={snap.next}"
        assert snap.values.get("skip_graph") is not True
        assert (snap.values.get("logic_graph") or {}).get("graph_type") == "flowchart"
