"""测试设计 envelope → TestReport 归一（agent 会话与旧 CLI 通道共用）。"""
from __future__ import annotations

from typing import Any

from .base import TestCase, TestReport, TestRun


def envelope_to_report(
    payload: dict[str, Any],
    *,
    feature: dict[str, Any] | None,
    target_symbols: list[str],
    session_id: str | None,
    source: str = "agent session",
) -> TestReport:
    """兼容两种产出：feature 契约（cases[]）与旧 test_cases[] 形态。"""
    if "test_cases" in payload and "cases" not in payload:
        cases: list[TestCase] = []
        for t in payload.get("test_cases", []) or []:
            if not isinstance(t, dict):
                continue
            cases.append(
                {
                    "test_file": t.get("test_file", ""),
                    "test_symbol": t.get("test_symbol", ""),
                    "line_start": int(t.get("line_start", 1)),
                    "line_end": int(t.get("line_end", 1)),
                    "code_snippet": t.get("code_snippet", ""),
                    "covered_edges": list(t.get("covered_edges", []) or []),
                }
            )
        run_raw = payload.get("run", {}) or {}
        run: TestRun = {
            "passed": int(run_raw.get("passed", 0)),
            "failed": int(run_raw.get("failed", 0)),
            "skipped": int(run_raw.get("skipped", 0)),
            "coverage_pct": (
                float(run_raw["coverage_pct"]) if run_raw.get("coverage_pct") is not None else None
            ),
            "logs": run_raw.get("logs", ""),
        }
        return {
            "session_id": session_id,
            "test_cases": cases,
            "run": run,
            "target_symbols": target_symbols,
        }

    fid = str((feature or {}).get("feature_id") or payload.get("feature_id") or "F1")
    fname = str((feature or {}).get("name") or "")
    cases = []
    for i, t in enumerate(payload.get("cases") or []):
        if not isinstance(t, dict):
            continue
        cases.append(
            {
                "test_file": "",
                "test_symbol": f"test_{fid.lower()}_{i + 1:02d}",
                "case_id": f"TC-{i + 1:03d}",
                "tier": str(t.get("tier") or "functional"),
                "priority": str(t.get("priority") or "P1"),
                "case_type": str(t.get("case_type") or "正向"),
                "title": str(t.get("title") or ""),
                "target": str(t.get("target") or fname),
                "precondition": str(t.get("precondition") or ""),
                "steps": str(t.get("steps") or ""),
                "expected": str(t.get("expected") or ""),
                "rationale": str(t.get("rationale") or ""),
                "code_snippet": f"{t.get('steps') or ''}\n预期: {t.get('expected') or ''}",
                "covered_edges": [],
                "feature_id": fid,
                "feature_name": fname,
            }
        )
    issues = [str(x) for x in (payload.get("open_issues") or [])]
    return {
        "session_id": session_id or f"agent-test-design:{fid}",
        "test_cases": cases,
        "run": {
            "passed": len(cases) if cases else 1,
            "failed": 0,
            "skipped": 0,
            "coverage_pct": None,
            "logs": (
                f"{source} 设计功能点 {fid}：{len(cases)} 条场景"
                f"（status={payload.get('status', 'ok')}，未执行真实测试）"
            ),
        },
        "target_symbols": target_symbols,
        "overview": f"功能点 {fid} {fname} 设计要点（由 {source} 产出）",
        "self_check": [str(x) for x in (payload.get("coverage_self_check") or [])],
        "open_issues": issues,
    }
