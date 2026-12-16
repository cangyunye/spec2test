"""业务线路沉淀：从已验收会话的真实执行事实归纳 setup / operation / teardown 草稿。

硬规则：
  - 没有真实测试执行记录（test_report.run.executed 为假）不生成；
  - 新生成步骤一律 unverified（teardown 不例外）；
  - src=thread:<tid> 的步骤 evidence 必须是事实包中逐字存在的片段，否则丢弃；
  - 与已有 runbook 合并时旧步骤原样保留，stale 时 verified 自动降级为 unverified。
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from .checklist.library import resolve_root, validate_rel_dir
from .llm_client import invoke_json
from .runbook import (
    SECTIONS,
    fingerprint,
    freshness,
    load_runbook,
    merge_steps,
    render_runbook_md,
    runbook_filename,
    validate_env_id,
)

_FACTS_LIMIT = 18000

SYSTEM_PROMPT = """你是测试资产沉淀专家。给定一次已通过验收的真实测试会话事实，归纳可复用的业务线路（runbook）步骤。

规则：
- 只写本次事实中真实出现过的做法，分三类：setup（数据/环境预置）、operation（关键操作）、teardown（清理数据/日志/收尾）；
- 每条步骤的 evidence 必须逐字复制事实中的命令、输出或描述片段（不要改写、不要归纳），没有证据就不要写这条；
- 不存原始数据快照或完整日志，只写「对哪个对象、按什么条件、怎么校验」的操作方法；
- 不确定的步骤宁可不写；teardown 只写事实里确实做了的收尾动作。"""

USER_TEMPLATE = """【业务归属】
{business}

【本次会话事实】
{facts}

请输出结构化步骤列表（JSON），section 取 setup / operation / teardown。"""


class RunbookStepDraft(BaseModel):
    section: str = Field(description="setup / operation / teardown")
    text: str = Field(description="一句话步骤：对哪个对象、做什么、怎么校验")
    evidence: str = Field(default="", description="事实中的逐字片段")


class RunbookDraft(BaseModel):
    steps: list[RunbookStepDraft] = Field(default_factory=list)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


def has_executed(state: dict[str, Any]) -> bool:
    report = state.get("test_report") or {}
    run = report.get("run") or {}
    return bool(run.get("executed"))


def build_facts(state: dict[str, Any]) -> str:
    """压出事实包（给 LLM + 作为 evidence 逐字校验的语料）。"""
    req = state.get("requirement") or {}
    report = state.get("test_report") or {}
    cases = []
    for c in (report.get("test_cases") or []):
        if not isinstance(c, dict):
            continue
        steps = c.get("steps")
        if isinstance(steps, list):
            steps = " → ".join(str(s) for s in steps)
        cases.append({
            "case_id": c.get("case_id"), "title": c.get("title"),
            "precondition": c.get("precondition"), "steps": steps,
            "expected": c.get("expected"),
        })
    scripts = state.get("test_scripts") or {}
    apply = state.get("code_apply") or {}
    facts = {
        "环境": {"environment_id": state.get("environment_id") or ""},
        "需求": {k: req.get(k) for k in ("project_context", "target_modules", "acceptance_criteria")},
        "采纳用例": state.get("adopted_cases") or [],
        "测试执行": {"run": report.get("run") or {}, "cases": cases,
                    "self_check": report.get("self_check") or []},
        "自动化脚本": {k: scripts.get(k) for k in ("generated", "mode", "dir", "files",
                                               "runners", "notes") if scripts.get(k) is not None},
        "代码落盘": {k: apply.get(k) for k in ("applied", "files", "backup_dir", "reason")
                    if apply.get(k) is not None},
    }
    text = json.dumps(facts, ensure_ascii=False, indent=2)
    return text[:_FACTS_LIMIT]


async def distill_runbook(
    state: dict[str, Any], tid: str, rel_dir: str, env_id: str
) -> dict[str, Any]:
    """归纳预览（不落盘）：返回 frontmatter + 合并后的 runbook_md。"""
    rel = validate_rel_dir(rel_dir)
    if not rel:
        raise ValueError(f"非法的业务目录名: {rel_dir!r}")
    eid = validate_env_id(env_id)
    if not has_executed(state):
        raise ValueError("本会话没有真实测试执行记录（test_report.run.executed 非真），不能沉淀业务线路")
    facts = build_facts(state)
    if not facts.strip():
        raise ValueError("本次会话没有可用于归纳的事实记录")
    raw = await invoke_json(
        SYSTEM_PROMPT,
        USER_TEMPLATE.format(business=rel, facts=facts),
        response_model=RunbookDraft,
        response_type="runbook_distill",
    )
    draft = RunbookDraft.model_validate(raw)
    corpus = _norm(facts)
    new_steps: list[dict[str, Any]] = []
    dropped = 0
    for item in draft.steps:
        sec = str(item.section or "").strip().lower()
        text = str(item.text or "").strip()
        ev = str(item.evidence or "").strip()
        if sec not in SECTIONS or not text or len(ev) < 4 or _norm(ev) not in corpus:
            dropped += 1
            continue
        new_steps.append({
            "section": sec, "text": text, "src": f"thread:{tid}",
            "status": "unverified", "evidence": ev, "verified_at": "", "run": "",
        })
    if not new_steps:
        raise ValueError("没有带真实证据的步骤可沉淀（证据必须逐字来自本次会话事实）")
    req = state.get("requirement") or {}
    root = resolve_root(str(req.get("project_root") or ""))
    scenario_path = root / rel / "scenario.md"
    scenario_text = scenario_path.read_text(encoding="utf-8") if scenario_path.is_file() else ""
    existing = load_runbook(root, rel, eid)
    stale = False
    diffs: list[str] = []
    if existing is not None:
        fr = freshness(existing, state, scenario_text)
        stale = fr["status"] == "stale"
        diffs = fr["diffs"]
    sections = merge_steps(existing, new_steps, downgrade=stale)
    meta = {
        "business": rel, "env_id": eid,
        **fingerprint(state, scenario_text),
        "source_thread": tid, "adopted_at": date.today().isoformat(),
    }
    return {
        "preview": {
            "rel_dir": rel,
            "env_id": eid,
            "filename": runbook_filename(eid),
            "runbook_md": render_runbook_md(meta, sections),
            "new_steps": len(new_steps),
            "dropped_steps": dropped,
            "existing": "stale" if stale else ("fresh" if existing is not None else "none"),
            "diffs": diffs,
        }
    }
