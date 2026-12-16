"""DevFlow ↔ agent_hub 桥：进程级会话宿主、阶段轮次、交互答复。

节点是同步函数（LangGraph .invoke），会话跑在 agent_hub 的常驻 loop 线程里，
所以这里只做阻塞提交，不做 asyncio.run —— 否则会把会话所在 loop 关掉。

一条流程线程一条会话：`state["agent_session"]` 是唯一的会话记录，阶段只追加轮次。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from agent_hub import SessionHost, SessionRef

from .agent_concurrency import agent_slot
from .config import settings

# 阶段 → Agent 原生模式（只读阶段用 plan，改码/测试用 build）
STAGE_MODE: dict[str, str] = {
    "clarify": "plan",
    "search": "plan",
    "graph": "plan",
    "code": "build",
    "test": "build",
}

_host: SessionHost | None = None
# 会话注册表：节点已 ensure 的会话，Provider 只拿得到 session_id，需要回查
_refs: dict[str, dict[str, Any]] = {}


def host() -> SessionHost:
    global _host
    if _host is None:
        _host = SessionHost(
            interaction_timeout=float(settings.AGENT_INTERACTION_TIMEOUT_SEC)
        )
    return _host


def shutdown() -> None:
    global _host
    if _host is not None:
        _host.shutdown()
        _host = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ref_from_state(state: dict[str, Any]) -> SessionRef | None:
    raw = state.get("agent_session") or {}
    if not raw.get("session_id"):
        return None
    try:
        return SessionRef.from_dict(raw)
    except TypeError:
        return None


def _default_mode(stage: str) -> str:
    return STAGE_MODE.get(stage, "build")


def ensure_session(
    state: dict[str, Any],
    *,
    stage: str,
    project_root: str,
    requirement_title: str = "",
) -> dict[str, Any]:
    """确保本线程有一条可用会话，返回更新后的 agent_session 字典。

    - 已有会话且仍 live → 直接复用（上下文连续）。
    - 已有会话但已断开 → 恢复同一会话标识（session/load 或 --session-id）。
    - 没有会话 → 新建，并按需分配需求输出目录。
    """
    current = dict(state.get("agent_session") or {})
    permission_mode = current.get("permission_mode") or settings.AGENT_PERMISSION_MODE
    read_roots = [str(project_root)]
    # 多代码仓库绑定：其它仓库根在只读权限内可见（cwd/可写仍以主 project_root 为准）
    for repo in (state.get("code_repos") or []):
        if isinstance(repo, dict) and repo.get("root") and repo.get("root") not in read_roots:
            read_roots.append(str(repo["root"]))
    outputs_root = current.get("output_dir") or settings.AGENT_OUTPUT_DIR

    if current.get("session_id"):
        ref = _ref_from_state(state)
        assert ref is not None
        try:
            if not host().is_live(ref.session_id):
                ref = host().resume_session(ref, read_roots=read_roots)
        except Exception:  # 恢复失败 → 交接重建，不静默续写
            ref = host().open_session(
                ref.agent,
                ref.cwd,
                permission_mode=ref.permission_mode,
                model=ref.model,
                output_dir=ref.output_dir,
                requirement_title=requirement_title,
                read_roots=read_roots,
                handoff_from=ref.session_id,
            )
        current.update(ref.to_dict())
        current["status"] = "active"
        current["updated_at"] = _now()
        _apply_stage_mode(ref, stage)
        _remember(current)
        return current

    ref = host().open_session(
        settings.AGENT_NAME,
        project_root,
        permission_mode=permission_mode,
        model=current.get("model") or (settings.AGENT_MODEL or None),
        mode=_default_mode(stage),
        output_dir=current.get("output_dir"),
        output_root=outputs_root,
        requirement_title=requirement_title or str((state.get("requirement") or {}).get("title") or ""),
        read_roots=read_roots,
        confirm_writes=settings.AGENT_CONFIRM_WRITES,
    )
    current.update(ref.to_dict())
    current["status"] = "active"
    current["updated_at"] = _now()
    _remember(current)
    return current


def _remember(session: dict[str, Any]) -> None:
    sid = session.get("session_id")
    if sid:
        _refs[str(sid)] = dict(session)


def state_for(session_id: str | None) -> dict[str, Any]:
    """按会话标识还原最小 state（Provider 侧用；未登记时只能按标识恢复）。"""
    if not session_id:
        return {"agent_session": {}}
    return {"agent_session": dict(_refs.get(session_id) or {"session_id": session_id})}


def remember_state(session: dict[str, Any]) -> None:
    """节点登记会话记录（不建会话、不做 I/O）。"""
    if session.get("session_id"):
        _remember(session)


def decision_digest(state: dict[str, Any]) -> str:
    """把门禁/用户决策压成一段用户轮次上下文，随下一阶段提示写回同一会话。

    门禁决策发生在图节点之间，Agent 看不到；不写回去，Agent 会按自己上一轮的
    理解继续，用户的驳回意见等于白填。
    """
    bits: list[str] = []
    if state.get("requirement_confirmed"):
        bits.append("需求已确认，可按当前需求推进")
    if state.get("review_feedback"):
        bits.append(f"用户驳回意见：{state['review_feedback']}")
    if state.get("graph_type"):
        bits.append(f"图种类：{state['graph_type']}")
    ctx = state.get("checklist_context") or {}
    if ctx.get("checklists"):
        names = [c.get("rel_dir") or c.get("name") or "" for c in ctx["checklists"]]
        bits.append("已加载业务检查清单：" + "、".join(n for n in names if n))
    adopted = state.get("adopted_cases")
    if adopted:
        bits.append(f"用户采纳用例 {len(adopted)} 条（采纳即评审通过）")
    if not bits:
        return ""
    return "### 用户决策（来自上一道门禁，在本会话生效）\n" + "\n".join(f"- {b}" for b in bits)


def _apply_stage_mode(ref: SessionRef, stage: str) -> None:
    """按阶段切 Agent 原生模式；切换失败不阻断（降级为当前模式）。"""
    target = _default_mode(stage)
    if ref.mode == target:
        return
    try:
        host().set_mode(ref, target)
    except Exception:  # noqa: BLE001 - 只读降级不该让阶段失败
        return


def turn(
    state: dict[str, Any],
    prompt: str,
    *,
    stage: str,
    on_event: Any = None,
    timeout: float | None = None,
) -> tuple[str, dict[str, Any]]:
    """提交一轮并返回 (文本, 更新后的 agent_session)。

    `on_event(event)` 用于把 Agent 的工具调用/消息推到 Web；轮内权限请求已经
    通过交互桥挂起等待答复，这里不需要另做处理。
    """
    ref = _ref_from_state(state)
    if ref is None:
        raise RuntimeError("agent_session 未建立，先调用 ensure_session()")
    with agent_slot():
        result = host().turn(ref, prompt, on_event=on_event, timeout=timeout)
    updated = dict(state.get("agent_session") or {})
    updated.update(ref.to_dict())
    updated["status"] = "active"
    updated["updated_at"] = _now()
    # 本轮的人工裁决（权限/提问）留痕：调用方据此决定能不能宣称「已确认」
    updated["last_interactions"] = result.interactions
    if result.timed_out:
        updated["status"] = "timeout"
    _remember(updated)
    return result.text, updated


def pending(session_id: str | None) -> list[dict[str, Any]]:
    if not session_id:
        return []
    ref = SessionRef(agent="", session_id=session_id, cwd="")
    try:
        return host().pending_interactions(ref)
    except KeyError:
        return []


def respond(session_id: str, interaction_id: str, value: str) -> bool:
    ref = SessionRef(agent="", session_id=session_id, cwd="")
    try:
        return host().respond(ref, interaction_id, value)
    except KeyError:
        return False


def close(state: dict[str, Any]) -> None:
    ref = _ref_from_state(state)
    if ref is not None:
        try:
            host().close_session(ref)
        except Exception:  # noqa: BLE001 - 关闭幂等
            pass


def probe_agent(name: str) -> dict[str, Any]:
    """探测单个 Agent（ACP 握手 / CLI），返回统一报告字段。"""
    import agent_hub

    info = agent_hub.probe_agents([name])[0]
    detail_bits = [f"agent: {info.name}"]
    if info.version:
        detail_bits.append(f"version: {info.version}")
    caps = info.capabilities or {}
    detail_bits.append(f"loadSession: {bool(caps.get('loadSession'))}")
    if info.notes:
        detail_bits.append("; ".join(info.notes))
    if not info.installed:
        detail_bits.append("未安装或 ACP 握手失败")
    return {
        "name": info.name,
        "title": info.title or info.name,
        "ok": info.installed,
        "detail": " | ".join(detail_bits),
        "version": info.version,
        "capabilities": caps,
        "enforcement": {k: v.value for k, v in (info.enforcement or {}).items()},
        "notes": info.notes,
        "hint": _INSTALL_HINTS.get(info.name.lower(), ""),
    }


# 未安装 / 未登录时给用户的下一步命令（与 doctor 的安装指引一致）
_INSTALL_HINTS: dict[str, str] = {
    "opencode": "curl -fsSL https://opencode.ai/install.sh | bash · 然后 opencode auth login",
    "pi": "npm install -g @mariozechner/pi-coding-agent · 然后运行一次 pi 登录",
}


def list_agents() -> list[dict[str, Any]]:
    """探测全部已知 Agent。

    固定探测全量而不是「当前 Agent + pi」：否则切到 pi 后 opencode 会从列表消失，
    UI 就再也切不回来。
    """
    import agent_hub

    return [probe_agent(name) for name in agent_hub.known_agents()]
