"""Checklist 路由测试：checklist_route_match 自动匹配并注入建议清单（无门禁）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from devflow.checklist.scaffold import init_library
from devflow.nodes import checklist_route as cr
from devflow.nodes.checklist_route import checklist_route_match
from devflow.orchestrator import build_graph_with_providers, initial_state


@pytest.fixture()
def lib(tmp_path) -> Path:
    init_library(tmp_path, with_example=True)
    return tmp_path


def _state(lib: Path) -> dict:
    return {
        "requirement": initial_state()["requirement"]
        | {
            "project_context": "订单支付系统，新增部分退款能力",
            "target_modules": ["refund"],
        },
        "checklist_routed": False,
        "checklist_route": None,
        "checklist_context": None,
    }


def _match_patch(monkeypatch, rel_dirs: list[str]):
    """把 LLM 匹配替换为确定性结果：命中 payment + 子业务 rel_dirs。"""
    from devflow.checklist.models import RouteMatch, RouteMatchBusiness, RouteMatchSub

    async def fake_match(text, root):
        return RouteMatch(
            businesses=[RouteMatchBusiness(name="payment", reason="涉及支付退款")],
            sub_businesses=[
                RouteMatchSub(business="payment", name=r.split("/")[-1]) for r in rel_dirs
            ],
        )

    monkeypatch.setattr(cr, "match_businesses", fake_match)


class TestMatchNode:
    def test_matched_loads_suggested_checklists(self, lib, monkeypatch):
        _match_patch(monkeypatch, ["payment/refund"])
        monkeypatch.setattr(cr, "resolve_root", lambda pr="": lib)
        out = checklist_route_match(_state(lib))
        assert out["checklist_routed"] is True
        cands = out["checklist_route"]["candidates"]
        assert cands[0]["rel_dir"] == "payment"
        assert cands[0]["children"][0]["rel_dir"] == "payment/refund"
        assert out["checklist_route"]["decision"] == "confirm"
        assert "payment/refund" in out["checklist_route"]["selected"]
        ctx = out["checklist_context"]
        assert ctx and ctx["checklists"]

    def test_no_match_marks_routed_without_context(self, lib, monkeypatch):
        from devflow.checklist.models import RouteMatch

        async def fake_match(text, root):
            return RouteMatch()

        monkeypatch.setattr(cr, "match_businesses", fake_match)
        monkeypatch.setattr(cr, "resolve_root", lambda pr="": lib)
        out = checklist_route_match(_state(lib))
        route = out["checklist_route"]
        assert out["checklist_routed"] is True
        assert route["candidates"] == []
        assert route["status"] == "no_match"
        assert route["business_count"] >= 1  # init_library 示例库至少 1 个业务
        assert out["checklist_context"] is None

    def test_empty_library_no_candidates(self, tmp_path, monkeypatch):
        """空库：status=empty_library、business_count=0（真实 match_businesses 对空库不调 LLM）。"""
        monkeypatch.setenv("DEVFLOW_CHECKLIST_ROOT", str(tmp_path / "no-lib"))
        out = checklist_route_match(_state(tmp_path))
        route = out["checklist_route"]
        assert route["status"] == "empty_library"
        assert route["business_count"] == 0
        assert route["candidates"] == []

    def test_explicit_selection_skips_llm_and_loads_picked(self, lib, monkeypatch):
        """新建任务显式选业务类型：不调 LLM 路由，直接加载所选业务清单。"""

        def _boom(*a, **k):
            raise AssertionError("显式选择了业务类型不应再调 LLM 路由")

        monkeypatch.setattr(cr, "match_businesses", _boom)
        monkeypatch.setattr(cr, "resolve_root", lambda pr="": lib)
        st = _state(lib) | {"checklist_selected": ["payment/refund"]}
        out = checklist_route_match(st)
        route = out["checklist_route"]
        assert out["checklist_routed"] is True
        assert route["status"] == "manual"
        assert route["decision"] == "confirm"
        assert route["selected"] == ["payment/refund"]
        ctx = out["checklist_context"]
        assert ctx and [c["rel_dir"] for c in ctx["checklists"]] == ["payment/refund"]

    def test_explicit_selection_without_checklist_skips_injection(self, lib, monkeypatch):
        monkeypatch.setattr(cr, "match_businesses", lambda *a, **k: None)
        monkeypatch.setattr(cr, "resolve_root", lambda pr="": lib)
        st = _state(lib) | {"checklist_selected": ["payment/missing"]}
        out = checklist_route_match(st)
        assert out["checklist_route"]["status"] == "no_checklist"
        assert out["checklist_route"]["decision"] == "skip"
        assert out["checklist_context"] is None

    def test_already_routed_passthrough(self, lib, monkeypatch):
        """回炉重生成路径：checklist_routed=True 时零开销放行（不调 LLM）。"""

        def _boom(*a, **k):
            raise AssertionError("已路由过不应再调 LLM")

        monkeypatch.setattr(cr, "match_businesses", _boom)
        st = _state(lib) | {"checklist_routed": True}
        assert checklist_route_match(st) == {}


class TestWiring:
    def test_match_feeds_test_gen_directly(self):
        g = build_graph_with_providers()
        nodes = set(g.get_graph().nodes)
        assert "checklist_route_match" in nodes
        assert "checklist_route_gate" not in nodes
        assert "feature_split" not in nodes
        assert "feature_gate" not in nodes
        edges = {(e.source, e.target) for e in g.get_graph().edges}
        assert ("checklist_route_match", "test_gen") in edges
        assert ("env_check", "checklist_route_match") in edges
