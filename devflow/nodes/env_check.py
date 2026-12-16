"""环境预检节点（env_check）：制图之后、动手之前。

需求回答「改什么」，这里回答「在哪测、怎么操作、什么不能做」。档案按需求自动
填充（seed_profile），再跑一次预检（工具链 / 编码 / 变更范围 / 可达性），结果落
checkpoint 供后续 test_script（生成脚本）与 test_run（真实执行）取平台、编码、
行尾、自动化模式。

不做人工确认：结论原样进 state，前端在产物卡里展示；用户要改档案用
`devflow env set`（下次进入本节点会按指纹自动重跑预检）。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..config import settings
from ..schemas import has_project_code
from ..state import GlobalState
from ..testenv import normalize_profile, profile_fingerprint, profile_is_empty, seed_profile

logger = logging.getLogger(__name__)


def _crashed_report(fingerprint: str, error: BaseException) -> dict[str, Any]:
    """预检自身异常也要如实落 state，不能静默吞掉装作通过。"""
    check = {"id": "preflight.crash", "label": "环境预检", "status": "fail",
             "detail": f"预检执行异常：{type(error).__name__}: {str(error)[:200]}",
             "hint": "流程继续；若持续出现请排查后重试"}
    return {
        "schema": 1, "ran": False, "ok": False,
        "counts": {"ok": 0, "warn": 0, "fail": 1, "skip": 0, "unknown": 0},
        "checks": [check], "detected": {}, "fingerprint": fingerprint,
    }


async def _check_async(state: GlobalState) -> dict[str, Any]:
    from ..preflight import run_preflight

    req = state.get("requirement") or {}
    has_code = has_project_code(req)
    out: dict[str, Any] = {"current_stage": "search" if has_code else "test"}
    if not settings.ENV_REVIEW_ENABLED:
        return out
    profile = state.get("env_profile")
    if profile is None:
        profile = seed_profile(req)  # 仅需求模式没有可执行对象 → None
    if profile is None or (not has_code and profile_is_empty(profile)):
        return out
    profile = normalize_profile(profile)
    if profile != state.get("env_profile"):
        out["env_profile"] = profile
    fingerprint = profile_fingerprint(profile, req)
    cached = state.get("env_preflight")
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
    """预检节点：读 state.env_profile / requirement，写 env_profile（归一 / 自动填充）、
    env_preflight 与 current_stage（有代码 search / 仅需求 test）。"""
    return asyncio.run(_check_async(state))


__all__ = ["env_check_node"]
