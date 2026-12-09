"""测试环境门禁（env_check → env_review）：需求解读之后、指导测试之前。

需求回答「改什么」，到这里要回答「在哪测、怎么操作、动哪些代码、什么不能做」。
自动化马上要动手（改文件、起进程）了，这些条件必须有人确认过。

两段式（与清单路由同构）：预检在 env_check 跑完并落 checkpoint，门禁 env_review
恢复重放时只读 state，不重复探测。

流转：
  - env_check：档案为空先按 requirement 自动填充（代码模式），再跑预检；
    档案 + 项目根的指纹没变 → 复用上次的报告（零重复探测）
  - env_review：代码模式必弹；仅需求模式只有带环境信息才弹。门禁上可就地改档案：
      confirm（可带字段修改）→ 确认，进入代码检索 / 测试设计
      recheck（带字段修改）  → 改完重新预检：回 env_check 再弹一次
      skip                    → 知悉风险继续 / 不提供环境信息
    字段改出非法值（平台写错、端口非数字）→ 带着 env_errors 走 recheck 路由再弹一次，
    让用户改。刻意不在本节点里循环调第二次 interrupt：LangGraph 在同一次执行里二次
    中断后 snapshot.next 为空（只有 tasks 上挂着中断），靠 next 识别门禁的客户端
    （Web 刷新恢复 / CLI / auto_run）会漏掉这个状态；回 env_check 再进来永远是「首次中断」。
  - ENV_REVIEW_ENABLED=0：整环节关闭，回到旧行为（预检不跑、门禁不弹）。

resume 值兼容：
  - "confirm" / "approve" / "skip" / "recheck"（CLI 旧路径）
  - {"decision": "confirm", "fields": {"platform": "windows", ...}}（点路径就地修改）
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from langgraph.types import interrupt

from ..config import settings
from ..schemas import has_project_code
from ..state import GlobalState
from ..testenv import (
    AUTO_KEY,
    AUTOMATION_MODES,
    apply_env_fields,
    derive_automation_mode,
    env_fields,
    gate_summary,
    mode_executability,
    normalize_profile,
    profile_fingerprint,
    profile_is_empty,
    public_profile,
    seed_profile,
    suggested_prohibitions,
    validate_profile,
)

logger = logging.getLogger(__name__)

_CONFIRM_WORDS = ("confirm", "approve", "ok", "确认")


def _decision(resume: Any) -> tuple[str, dict[str, Any] | None]:
    """resume 值 → (decision, fields)。未知决策按 skip 处理：不冒充「已确认」。"""
    if isinstance(resume, dict):
        decision = str(resume.get("decision") or "").strip().lower()
        fields = resume.get("fields")
        return decision, (fields if isinstance(fields, dict) else None)
    return str(resume or "").strip().lower(), None


def env_review_payload(state: GlobalState) -> dict[str, Any]:
    """门禁载荷（节点与 Web 回放端点共用；不落 checkpoint，须可由 state 重算）。"""
    req = state.get("requirement") or {}
    has_code = has_project_code(req)
    profile = normalize_profile(state.get("env_profile"))
    preflight = state.get("env_preflight")
    stack = (((preflight or {}).get("detected") or {}).get("stack") or []) if preflight else []
    mode = derive_automation_mode(profile, has_code=has_code, stack=stack)
    executable, reason = mode_executability(mode, profile)
    return {
        "type": "env_review",
        "mode": "with_code" if has_code else "no_code",
        "profile": public_profile(profile),
        "fields": env_fields(profile),
        "preflight": preflight,
        "summary": gate_summary(preflight),
        "automation": {
            "id": mode,
            "label": AUTOMATION_MODES[mode]["label"],
            "executable": executable,
            "reason": reason,
        },
        "suggestions": ((preflight or {}).get("suggestions") or suggested_prohibitions(profile)),
        "seeded": list(profile.get(AUTO_KEY) or []),
        "errors": list(state.get("env_errors") or []),  # 上一轮改出非法值时的错误清单
    }


# ═══════════════════════════════════════════════════════════════════
# env_check：自动填充 + 预检（结果落 checkpoint）
# ═══════════════════════════════════════════════════════════════════


def _crashed_report(fingerprint: str, error: BaseException) -> dict[str, Any]:
    """预检自身异常也要如实出现在门禁上，不能静默吞掉装作通过。"""
    check = {"id": "preflight.crash", "label": "环境预检", "status": "fail",
             "detail": f"预检执行异常：{type(error).__name__}: {str(error)[:200]}",
             "hint": "可跳过环境确认继续；若持续出现请排查后重试"}
    return {
        "schema": 1, "ran": False, "ok": False,
        "counts": {"ok": 0, "warn": 0, "fail": 1, "skip": 0, "unknown": 0},
        "checks": [check], "detected": {}, "fingerprint": fingerprint,
    }


async def _check_async(state: GlobalState) -> dict[str, Any]:
    from ..preflight import run_preflight

    if not settings.ENV_REVIEW_ENABLED:
        return {}
    req = state.get("requirement") or {}
    has_code = has_project_code(req)
    profile = state.get("env_profile")
    if profile is None:
        profile = seed_profile(req)  # 仅需求模式没有可执行对象 → None
    if profile is None or (not has_code and profile_is_empty(profile)):
        return {}
    profile = normalize_profile(profile)
    if state.get("env_errors"):
        # 上一轮门禁上改出了非法值：带着错误清单直接回门禁，不给一份非法档案跑预检
        return {"env_profile": profile} if profile != state.get("env_profile") else {}
    fingerprint = profile_fingerprint(profile, req)
    cached = state.get("env_preflight")
    out: dict[str, Any] = {}
    if profile != state.get("env_profile"):
        out["env_profile"] = profile
    if cached and cached.get("fingerprint") == fingerprint:
        return out  # 档案与项目根都没变：复用上次报告
    try:
        # 预检里有子进程与网络探测（带超时）：放线程池，不卡事件循环
        report = await asyncio.to_thread(
            run_preflight, profile, req, with_versions=settings.ENV_PREFLIGHT_VERSIONS
        )
    except Exception as e:  # noqa: BLE001 - 预检崩溃要可见，不能让整条流程 abort
        logger.exception("环境预检执行失败")
        report = _crashed_report(fingerprint, e)
    out["env_preflight"] = report
    return out


def env_check_node(state: GlobalState) -> dict[str, Any]:
    """预检节点：读 state.env_profile / requirement，写 env_profile（归一 / 自动填充）与 env_preflight。"""
    return asyncio.run(_check_async(state))


# ═══════════════════════════════════════════════════════════════════
# env_review：环境确认门禁
# ═══════════════════════════════════════════════════════════════════


def _next_stage(state: GlobalState) -> str:
    return "search" if has_project_code(state.get("requirement")) else "test"


def env_review_node(state: GlobalState) -> dict[str, Any]:
    """环境确认中断：展示档案 + 预检报告，等用户确认 / 重新预检 / 跳过。

    恢复重放：预检报告已由 env_check 落 checkpoint，interrupt() 直接返回 resume 值。
    """
    if not settings.ENV_REVIEW_ENABLED:
        return {"env_confirmed": True, "env_decision": "disabled"}
    req = state.get("requirement") or {}
    if state.get("env_confirmed"):
        return {}
    has_code = has_project_code(req)
    profile = normalize_profile(state.get("env_profile"))
    if not has_code and profile_is_empty(profile):
        # 仅需求模式且没有任何环境信息：没有可确认的执行条件，静默放行
        return {"env_confirmed": True, "env_decision": "auto"}

    decision, fields = _decision(interrupt(env_review_payload({**state, "env_profile": profile})))
    if fields:
        profile = apply_env_fields(profile, fields)
    out: dict[str, Any] = {"env_profile": profile, "env_errors": []}
    if decision == "recheck":
        # 改了档案要重新预检：清掉缓存的报告，回 env_check
        out.update({"env_preflight": None, "env_confirmed": False, "env_decision": "recheck"})
        return out
    if decision not in _CONFIRM_WORDS:
        # skip / 未知决策：知悉风险继续，不冒充「已确认」
        out.update({"env_confirmed": True, "env_decision": "skip",
                    "current_stage": _next_stage(state)})
        return out
    errors = validate_profile(profile)
    if errors:
        # 非法值：带着错误清单重新弹一次（经 env_check 回本节点，见模块说明）
        out.update({"env_confirmed": False, "env_decision": "recheck", "env_errors": errors})
        return out
    out.update({"env_confirmed": True, "env_decision": "confirm", "current_stage": _next_stage(state)})
    return out


def route_after_env_review(state: GlobalState) -> str:
    """重新预检 / 非法值回弹 → 回 env_check；否则按是否提供项目代码分流。"""
    if str(state.get("env_decision") or "") == "recheck" or state.get("env_errors"):
        return "recheck"
    return "code" if has_project_code(state.get("requirement")) else "design"


__all__ = ["env_check_node", "env_review_node", "env_review_payload", "route_after_env_review"]
