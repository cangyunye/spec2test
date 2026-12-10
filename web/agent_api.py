"""Agent 选择、模型列表、轮内交互（权限请求 / Agent 提问）的 Web 接口。

放在独立 router 里，避免 web/server.py 继续膨胀；server.py 挂载即可。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from devflow import agent_runtime
from devflow.config import settings

router = APIRouter(prefix="/api/agents", tags=["agents"])
interactions_router = APIRouter(prefix="/api/sessions", tags=["interactions"])


class ActiveAgentBody(BaseModel):
    name: str | None = None
    model: str | None = None


class PermissionModeBody(BaseModel):
    mode: str


class InteractionAnswer(BaseModel):
    value: str


@router.get("")
def list_agents() -> dict[str, Any]:
    """已配置 Agent 的能力 / 权限强制级别 / 当前选择。"""
    reports = agent_runtime.list_agents()
    return {
        "agents": reports,
        "active": {"name": settings.AGENT_NAME, "model": settings.AGENT_MODEL},
        "permission_mode": settings.AGENT_PERMISSION_MODE,
    }


@router.get("/{name}/models")
def list_agent_models(name: str, refresh: int = 0) -> dict[str, Any]:
    """列出该 Agent 支持的模型（refresh=1 重新探测）。"""
    import agent_hub

    try:
        models = agent_hub.list_models(name, refresh=bool(refresh))
    except Exception as e:  # noqa: BLE001 - 探测失败要能给前端原因
        raise HTTPException(400, f"{name} 模型列表获取失败: {e}")
    return {
        "agent": name,
        "models": [{"id": m.id, "name": m.name, "description": m.description} for m in models],
        "active": settings.AGENT_MODEL if name == settings.AGENT_NAME else None,
    }


@router.post("/active")
def set_active_agent(body: ActiveAgentBody) -> dict[str, Any]:
    """切换默认 Agent / 模型（进程内生效，不改 .env）。

    只影响**新建会话**：已建立的会话继续用原 Agent（v1 不做跨 Agent 失败转移与
    中途换 Agent 的交接，见库 README「Thread selection and scheduling」）。
    """
    if body.name:
        if body.name not in agent_hub_names():
            raise HTTPException(404, f"未知 Agent: {body.name!r}")
        settings.AGENT_NAME = body.name
    if body.model is not None:
        settings.AGENT_MODEL = body.model
    return {"active": {"name": settings.AGENT_NAME, "model": settings.AGENT_MODEL}}


@router.post("/mode")
def set_permission_mode(body: PermissionModeBody) -> dict[str, Any]:
    """设置会话权限模式（对**新建会话**生效；进行中的会话继续用建会话时的模式）。

    中途改模式要重建会话（Agent 侧的权限规则在进程启动时编译），会把上下文交接一遍；
    v1 不做热切，避免用户以为切了只读却在写盘。
    """
    allowed = {"plan", "scope", "build", "auto"}
    if body.mode not in allowed:
        raise HTTPException(400, f"未知权限模式: {body.mode!r}（可选 {'/'.join(sorted(allowed))}）")
    settings.AGENT_PERMISSION_MODE = body.mode
    return {"permission_mode": settings.AGENT_PERMISSION_MODE, "applies_to": "new_sessions"}


@router.post("/check")
async def check_agents() -> dict[str, Any]:
    """即时复检（不等服务重启）。"""
    import asyncio

    return {"agents": await asyncio.to_thread(agent_runtime.list_agents)}


def agent_hub_names() -> list[str]:
    import agent_hub

    return agent_hub.known_agents()


def _session_id(tid: str) -> str | None:
    """从线程 checkpoint 取 agent 会话标识（无会话时 None）。"""
    from web.server import _config, _thread_exists, build_graph_with_providers

    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    snap = build_graph_with_providers().get_state(_config(thread_id=tid))
    return str(((snap.values or {}).get("agent_session") or {}).get("session_id") or "") or None


@interactions_router.get("/{tid}/interactions")
def pending_interactions(tid: str) -> dict[str, Any]:
    """本线程当前挂起等待答复的权限请求 / Agent 提问。"""
    return {"session_id": _session_id(tid), "interactions": agent_runtime.pending(_session_id(tid))}


@interactions_router.post("/{tid}/interactions/{interaction_id}")
def answer_interaction(tid: str, interaction_id: str, body: InteractionAnswer) -> dict[str, Any]:
    """答复一条交互；答复后 Agent 轮次继续（超出时限会按拒绝/取消收尾）。"""
    sid = _session_id(tid)
    if not sid:
        raise HTTPException(409, "该会话还没有 Agent 会话")
    if not agent_runtime.respond(sid, interaction_id, body.value):
        raise HTTPException(404, f"交互不存在或已超时: {interaction_id}")
    return {"answered": True, "interaction_id": interaction_id, "value": body.value}
