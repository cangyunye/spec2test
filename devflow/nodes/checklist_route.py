"""用例设计前的 Checklist 路由（checklist_route_match，自动，不弹门禁）。

按需求文本匹配 .checklist 业务清单库，把建议（suggested）的业务/子业务清单直接
加载进 checklist_context 供用例设计参考；库为空 / 无匹配则静默跳过。

清单库本身是给人回顾修改的（`.checklist` 格式保留），匹配结果与候选树都写进
state.checklist_route，前端产物卡可展示「本次注入了哪些清单」。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ..checklist.library import (
    build_candidates,
    load_checklists,
    resolve_root,
    scan_business_types,
    validate_rel_dir,
)
from ..checklist.routing import match_businesses, summarize_requirement
from ..runbook import collect_runbooks
from ..state import GlobalState


def _runbook_patch(root: Path, rel_dirs: list[str], state: GlobalState) -> dict[str, Any]:
    route, ctx = collect_runbooks(state, root, rel_dirs)
    return {"runbook_route": route, "runbook_context": ctx}


async def _match_async(state: GlobalState) -> dict[str, Any]:
    req = state.get("requirement") or {}
    root = resolve_root(str(req.get("project_root") or ""))
    text = summarize_requirement(req)
    business_count = len(scan_business_types(root))
    match = await match_businesses(text, root)
    candidates = build_candidates(root, match) if match.businesses else []
    status = (
        "matched" if candidates
        else "empty_library" if business_count == 0
        else "no_match"
    )
    return {
        "checklist_route": {
            "root": str(root),
            "candidates": [c.model_dump() for c in candidates],
            "status": status,
            "business_count": business_count,
        }
    }


def _suggested(candidates: list[dict[str, Any]]) -> list[str]:
    """候选树 → 建议加载的 rel_dir 列表（业务与其建议子业务）。"""
    picked: list[str] = []
    for biz in candidates:
        if biz.get("suggested", True):
            picked.append(str(biz["rel_dir"]))
        for sub in biz.get("children") or []:
            if sub.get("suggested", True):
                picked.append(str(sub["rel_dir"]))
    return picked


def checklist_route_match(state: GlobalState) -> dict[str, Any]:
    """匹配业务清单并直接注入建议清单（回炉重生成由 checklist_routed 放行）。

    新建任务时显式选择了业务类型 → 跳过 LLM 路由，直接加载所选业务清单；
    未选择则沿用 AI 按需求自动匹配（允许无匹配 = 自主判断用例点）。
    """
    if state.get("checklist_routed"):
        return {}
    req = state.get("requirement") or {}
    root = resolve_root(str(req.get("project_root") or ""))
    picked = [
        rel for raw in (state.get("checklist_selected") or [])
        if (rel := validate_rel_dir(str(raw)))
    ]
    if picked:
        loaded = load_checklists(root, picked)
        loaded_rels = [str(c["rel_dir"]) for c in loaded]
        return {
            "checklist_routed": True,
            "checklist_route": {
                "root": str(root),
                "candidates": [],
                "status": "manual" if loaded else "no_checklist",
                "business_count": len(scan_business_types(root)),
                "decision": "confirm" if loaded else "skip",
                "selected": loaded_rels,
            },
            "checklist_context": (
                {"root": str(root), "checklists": loaded} if loaded else None
            ),
            **_runbook_patch(root, picked, state),
        }
    route = asyncio.run(_match_async(state))["checklist_route"]
    selected = _suggested(route["candidates"])
    loaded = load_checklists(Path(str(route.get("root") or "")), selected) if selected else []
    return {
        "checklist_routed": True,
        "checklist_route": {
            **route,
            "decision": "confirm" if loaded else "skip",
            "selected": selected if loaded else [],
        },
        "checklist_context": (
            {"root": route.get("root", ""), "checklists": loaded} if loaded else None
        ),
        **_runbook_patch(Path(str(route.get("root") or "")), selected, state),
    }


__all__ = ["checklist_route_match"]
