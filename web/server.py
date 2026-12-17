"""Web Shell：FastAPI 服务，复用现有 LangGraph 全链路（CLI 的孪生客户端）。

架构原则：
  - 图/checkpoint/provider 全量复用 devflow.orchestrator / cli 辅助
  - 事件协议与 CLI 共用 devflow.events.events_from_stream（单一事件源）
  - 推进请求（POST message/gate/revert）立即返回，图在后台线程跑完；
    进度经 per-tid RunBus 缓冲（seq 单调递增），GET /events 订阅：
    先回放缓冲（after=游标，断线重连零丢失），再实时 tail 到 stream_end。
    客户端断开/换会话/关浏览器都不影响运行，回来按游标续看。
  - 同一会话同一时刻只允许一个 run（per-tid 锁），防 checkpoint 并发写
  - 进行中的 run 落 data/runs/<tid>.json 标记：服务重启时扫描，对停在
    非门禁节点（半途）的会话自动 stream(None) 续跑

启动：
  cp .env.example .env   # 按需配置 DEVFLOW_AGENT / AGENT_MODEL
  python3 -m uvicorn web.server:app --port 8100
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import HumanMessage
from langgraph.types import Command
from pydantic import BaseModel

from devflow import agent_runtime
from devflow.artifacts_docs import (
    DIAGRAM_MODES,
    artifacts_dir_for,
    docs_bundle_zip,
    normalize_diagram_mode,
    sync_artifacts,
)
from devflow.case_library import register_cases as register_adopted_cases
from devflow.cli import _config, _thread_exists, apply_assignments
from devflow.checklist.library import validate_rel_dir
from devflow.config import legacy_env_warnings, settings
from devflow.doc_reader import read_doc
from devflow.feature_split import next_case_id
from devflow.notices import first_run_notice
from devflow.events import events_from_stream
from devflow.orchestrator import (
    _get_sqlite_conn,
    build_graph_with_providers,
    checkpoint_delete_thread,
    checkpoint_lock,
    initial_state,
)
from devflow.timetravel import list_steps, revert as revert_thread

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="DevFlow Web Shell", docs_url=None, redoc_url=None)


@app.middleware("http")
async def no_cache_web_shell(request, call_next):
    """本地 Web Shell 静态壳不缓存：避免 index.html 与 app.js 版本错配致按钮无响应。"""
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


# per-thread 流锁：同一会话串行推进，避免并发 stream 写同一 checkpoint
_tid_locks: dict[str, asyncio.Lock] = {}


def _tid_lock(tid: str) -> asyncio.Lock:
    if tid not in _tid_locks:
        _tid_locks[tid] = asyncio.Lock()
    return _tid_locks[tid]


# ═══════════════════════════════════════════════════════════════════
# RunBus：per-tid 运行事件总线（缓冲重放 + 多客户端实时订阅）
# ═══════════════════════════════════════════════════════════════════


@dataclass
class RunBus:
    seq: int = 0                                    # 会话内单调递增游标（跨 run 不清零）
    buffer: deque = field(default_factory=deque)    # [(seq, event)]，本 run 全部事件
    subscribers: set = field(default_factory=set)   # 实时订阅者的 asyncio.Queue
    running: bool = False
    task: asyncio.Task | None = None
    stop_requested: bool = False                    # 用户终止：线程循环在下一个流事件边界生效


_buses: dict[str, RunBus] = {}


def _bus(tid: str) -> RunBus:
    if tid not in _buses:
        _buses[tid] = RunBus()
    return _buses[tid]


def _session_running(tid: str) -> bool:
    return _bus(tid).running or _tid_lock(tid).locked()


def _push_bus_event(tid: str, event: dict[str, Any]) -> None:
    """不驱动图的外部状态变更 → 手工写事件总线（在线订阅端实时收到）。"""
    bus = _bus(tid)
    bus.seq += 1
    bus.buffer.append((bus.seq, event))
    for sub in list(bus.subscribers):
        sub.put_nowait((bus.seq, event))


# ── run 落盘标记：服务重启时扫描续跑 ────────────────────────────────


def _runs_dir() -> Path:
    return Path(settings.CHECKPOINT_SQLITE_PATH).parent / "runs"


def _mark_run(tid: str) -> None:
    try:
        d = _runs_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{tid}.json").write_text(
            json.dumps({"started_at": time.time(), "pid": os.getpid()}), encoding="utf-8"
        )
    except OSError:
        pass  # 标记尽力而为；失败只影响重启续跑


def _clear_run_mark(tid: str) -> None:
    try:
        (_runs_dir() / f"{tid}.json").unlink(missing_ok=True)
    except OSError:
        pass


# interrupt 门禁节点：停在这些位置 = 等用户决策，重启后不自动跑
_GATE_NODES = {"requirement_review", "review"}


def _gate_pending(graph: Any, tid: str) -> bool:
    """会话是否停在门禁 interrupt 上（有挂起 task 且带 interrupts）。

    不能只看 snap.next 非空——新建会话 update_state 后 next 也非空。
    此时从消息通道再发输入会从 START 重跑一轮、脱离挂起点的恢复上下文，
    必须先由门禁通道（Command(resume)）完成决策。
    """
    try:
        snap = graph.get_state(_config(thread_id=tid))
    except Exception:  # noqa: BLE001 - 状态读取失败不拦消息，交给正常流程暴露问题
        return False
    for task in getattr(snap, "tasks", ()) or ():
        if getattr(task, "interrupts", None):
            return True
    return False


def _paused_midway(graph: Any, tid: str) -> bool:
    """会话是否停在半途（用户终止后的暂停态）：有挂起任务、无门禁、已有进展。

    协作终止 break 掉 stream 生成器后，checkpoint 的 next 为空但 tasks 残留
    被打断的挂起任务（实测 stream(None) 会重跑该任务继续推进），所以判据是
    tasks 而非 next。四种停点据此区分：
      新鲜会话   tasks=[clarify_extract] 无中断  msgs=0        → 非半途（未开始）
      对话暂停   tasks=[]                                     → 非半途（等用户发言）
      门禁挂起   tasks 带 interrupts                          → 非半途（走门禁通道）
      终止半途   tasks 无中断 + msgs 非空                     → 半途，可 resume
    半途态下从消息通道再发输入会让 langgraph 从 START 重新规划整轮，
    必须先走 resume 通道（stream(None) 恢复挂起节点）。
    """
    try:
        snap = graph.get_state(_config(thread_id=tid))
    except Exception:  # noqa: BLE001 - 状态读取失败不拦操作，交给正常流程暴露问题
        return False
    tasks = list(getattr(snap, "tasks", ()) or ())
    if not tasks:
        return False
    for task in tasks:
        if getattr(task, "interrupts", None):
            return False  # 停在门禁 = 等决策，走门禁通道，不算半途
    return bool((snap.values or {}).get("messages"))


async def start_run(tid: str, input_msg: Any) -> dict[str, Any]:
    """把一次图推进放到后台执行，事件进 RunBus；立即返回。

    同一会话已有 run 在跑 → accepted=False。消费进度走 GET /events 订阅。
    """
    bus = _bus(tid)
    lock = _tid_lock(tid)
    if bus.running or lock.locked():
        return {"accepted": False, "reason": "该会话正在推进中"}
    await lock.acquire()
    bus.running = True
    bus.stop_requested = False  # 新 run 不继承上一轮的终止请求
    bus.buffer.clear()  # seq 继续递增，旧游标依然有效
    graph = build_graph_with_providers()
    bus.task = asyncio.create_task(_run_graph(graph, tid, input_msg, bus, lock))
    _mark_run(tid)
    return {"accepted": True, "last_seq": bus.seq}


async def _run_graph(graph: Any, tid: str, input_msg: Any, bus: RunBus, lock: asyncio.Lock) -> None:
    """后台推进图：同步 stream → to_thread → 事件写总线并广播。客户端断开无感。"""
    q: asyncio.Queue = asyncio.Queue()

    def run_unscoped() -> None:
        stopped = False
        try:
            for event in events_from_stream(
                graph.stream(input_msg, _config(thread_id=tid),
                             stream_mode=["updates", "messages", "custom"])
            ):
                if bus.stop_requested:
                    # 协作式终止：break 关闭 stream 生成器，checkpoint 停在最后
                    # 一次完整 superstep——与进程崩溃后的重启续跑同构，可 resume。
                    stopped = True
                    break
                q.put_nowait(event)
        except Exception as e:  # noqa: BLE001 — 事件流内任何异常都要落到前端
            q.put_nowait({"type": "error", "error": str(e)})
        finally:
            if stopped:
                q.put_nowait({"type": "stopped"})
            # 阶段边界自动同步人读交付文档（SUMMARY/SPEC/CASES/TASKS）；失败不影响主流程
        try:
            vals = graph.get_state(_config(thread_id=tid)).values or {}
            sync_artifacts(tid, vals)
        except Exception:  # noqa: BLE001
            logger.warning("同步交付文档失败 tid=%s", tid, exc_info=True)
        q.put_nowait({"type": "stream_end", "stage": "paused"})

    def run() -> None:
        from devflow import llm_agent

        with llm_agent.task_scope(tid):
            run_unscoped()

    thread_task = asyncio.create_task(asyncio.to_thread(run))
    try:
        while True:
            event = await asyncio.wait_for(q.get(), timeout=600)
            bus.seq += 1
            bus.buffer.append((bus.seq, event))
            for sub in list(bus.subscribers):
                sub.put_nowait((bus.seq, event))
            if event.get("type") == "stream_end":
                break
    except asyncio.TimeoutError:
        event = {"type": "error", "error": "推进超时（单事件等待超过 600s），已结束本次运行"}
        bus.seq += 1
        bus.buffer.append((bus.seq, event))
        for sub in list(bus.subscribers):
            sub.put_nowait((bus.seq, event))
    except Exception as e:  # noqa: BLE001
        event = {"type": "error", "error": str(e)}
        bus.seq += 1
        bus.buffer.append((bus.seq, event))
        for sub in list(bus.subscribers):
            sub.put_nowait((bus.seq, event))
    finally:
        bus.running = False
        bus.task = None
        _clear_run_mark(tid)
        if not thread_task.done():
            await asyncio.shield(thread_task)  # 跑完落盘（断线/超时后的收尾与旧版一致）
        lock.release()


async def _events_gen(bus: RunBus, after: int):
    """SSE 生成器：先回放缓冲 seq>after，再实时 tail；run 结束（stream_end）后关闭。

    空闲 15s 发 SSE 注释行保活；首帧 stream_meta 让客户端对齐游标与运行态。
    """
    q: asyncio.Queue = asyncio.Queue()
    bus.subscribers.add(q)  # 先订阅再回放：间隙事件进 q，按 seq 去重，零丢失
    seen = after
    try:
        yield _sse({"type": "stream_meta", "seq": bus.seq, "running": bus.running})
        for seq, ev in list(bus.buffer):
            if seq > after:
                seen = seq
                yield _sse({**ev, "seq": seq})
        if not bus.running and bus.buffer and bus.buffer[-1][1].get("type") == "stream_end":
            return  # 上一轮已完整结束，回放完即收
        while True:
            try:
                seq, ev = await asyncio.wait_for(q.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            if seq <= seen:
                continue
            seen = seq
            yield _sse({**ev, "seq": seq})
            if ev.get("type") == "stream_end":
                return
    finally:
        bus.subscribers.discard(q)


# ═══════════════════════════════════════════════════════════════════
# 请求体
# ═══════════════════════════════════════════════════════════════════


class CodeRepoBindingBody(BaseModel):
    repo_id: str
    source: str = "local"        # local | git
    branch: str = ""             # 显式分支：git 源必填；本地 Git 仓必填并与实际分支一致


class CreateSession(BaseModel):
    thread_id: str | None = None
    set_fields: list[str] = []   # 等价 --set：["project_root=/workspace", ...]
    set_env: list[str] = []      # 等价 --set-env：["platform=windows", "encoding=gbk", ...]
    artifacts_auto: bool | None = None  # 是否自动同步交付文档（None=用全局默认）
    diagram_mode: str | None = None     # off | mermaid | archify（None=用全局默认）
    environment_id: str = ""     # 全局部署环境文档 id（可选）
    code_repos: list[CodeRepoBindingBody] = []  # 本需求启用的代码仓库（多仓 + 显式分支）
    checklist_businesses: list[str] = []  # 新建任务显式指定的业务类型 rel_dir（空 = AI 自动路由）
    notebook_ref: str = ""      # 需求记事本条目 "<line_id>/<entry_id>"（可选，建会话时回链时间线）


class NotebookLineBody(BaseModel):
    id: str = ""
    name: str = ""
    description: str = ""
    body: str = ""


class NotebookEntryBody(BaseModel):
    title: str = ""
    note: str = ""
    change_type: str = "new"


class NotebookEntryUpdate(BaseModel):
    title: str | None = None
    note: str | None = None
    change_type: str | None = None
    plan: str | None = None


class NotebookChatBody(BaseModel):
    message: str


class EnvironmentNormalizeBody(BaseModel):
    text: str = ""
    env_id: str = ""
    name: str = ""
    kind: str = ""
    platforms: list[str] = []
    services: list[str] = []
    apps: list[str] = []


class EnvironmentSaveBody(BaseModel):
    id: str
    content: str = ""
    text: str = ""
    name: str = ""
    kind: str = ""
    platforms: list[str] = []
    services: list[str] = []
    apps: list[str] = []


class RepoBody(BaseModel):
    id: str
    name: str = ""
    local_path: str = ""
    git_url: str = ""
    apps: list[str] = []
    description: str = ""


class SessionEnvironmentBody(BaseModel):
    environment_id: str = ""
    code_repos: list[CodeRepoBindingBody] = []


class SendMessage(BaseModel):
    text: str


class GateDecision(BaseModel):
    decision: str                # approve / reject / confirm / skip
    comment: str | None = None   # reject 时的修改意见（可选）
    selected: list[str] | None = None  # checklist_route 门禁：确认加载的业务路径
    fields: dict[str, Any] | None = None  # requirement_review 门禁：就地修改的字段（点路径 → 值）
    answers: dict[str, str] | None = None  # feature_questions 门禁：{问题原文: 回答}


# ═══════════════════════════════════════════════════════════════════
# 全局环境文档库 + 代码仓库库（独立配置，需求/会话绑定时组合）
# ═══════════════════════════════════════════════════════════════════


@app.get("/api/environments")
def api_list_environments(project_root: str = "") -> dict[str, Any]:
    from devflow.environments import list_environments, resolve_root

    return {
        "root": str(resolve_root(project_root)),
        "environments": list_environments(project_root),
    }


@app.get("/api/environments/{env_id}")
def api_get_environment(env_id: str, project_root: str = "") -> dict[str, Any]:
    from devflow.environments import get_environment

    rec = get_environment(env_id, project_root)
    if rec is None:
        raise HTTPException(404, f"环境不存在: {env_id}")
    return rec


@app.post("/api/environments/normalize")
async def api_normalize_environment(body: EnvironmentNormalizeBody) -> dict[str, Any]:
    from devflow.environments import normalize_environment_doc

    return await normalize_environment_doc(
        body.text,
        env_id=body.env_id,
        name=body.name,
        kind=body.kind,
        platforms=body.platforms,
        services=body.services,
        apps=body.apps,
    )


@app.post("/api/environments")
async def api_save_environment(body: EnvironmentSaveBody) -> dict[str, Any]:
    from devflow.environments import (
        missing_info_hints,
        normalize_environment_doc,
        save_environment,
    )

    content = str(body.content or "").strip()
    text = str(body.text or "").strip()
    override = {
        "name": body.name, "kind": body.kind,
        "platforms": body.platforms, "services": body.services, "apps": body.apps,
    }
    ai_norm = False
    hints: list[str] = []
    if not content and text:
        norm = await normalize_environment_doc(
            text, env_id=body.id, name=body.name, kind=body.kind,
            platforms=body.platforms, services=body.services, apps=body.apps,
        )
        content, ai_norm, hints = norm["content"], norm["ai_normalized"], norm["hints"]
    elif content and not content.lstrip().startswith("---"):
        # 用户直接保存自然语言正文：自动规范化补头部
        norm = await normalize_environment_doc(
            content, env_id=body.id, name=body.name, kind=body.kind,
            platforms=body.platforms, services=body.services, apps=body.apps,
        )
        content, ai_norm, hints = norm["content"], norm["ai_normalized"], norm["hints"]
    try:
        rec = save_environment(body.id, content, name=body.name, meta_override=override)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not hints:
        hints = missing_info_hints(
            {"name": rec.get("name"), "kind": rec.get("kind"),
             "platforms": rec.get("platforms"), "services": rec.get("services"),
             "apps": rec.get("apps")},
            rec.get("body", ""),
        )
    return {**rec, "ai_normalized": ai_norm, "hints": hints}


@app.delete("/api/environments/{env_id}")
def api_delete_environment(env_id: str) -> dict[str, Any]:
    from devflow.environments import delete_environment

    if not delete_environment(env_id):
        raise HTTPException(404, f"环境不存在: {env_id}")
    return {"deleted": env_id}


@app.get("/api/repos")
def api_list_repos(project_root: str = "") -> dict[str, Any]:
    from devflow.code_repos import list_repos, resolve_root

    return {"root": str(resolve_root(project_root)), "repos": list_repos(project_root)}


@app.get("/api/repos/{repo_id}")
def api_get_repo(repo_id: str, project_root: str = "") -> dict[str, Any]:
    from devflow.code_repos import get_repo

    rec = get_repo(repo_id, project_root)
    if rec is None:
        raise HTTPException(404, f"代码仓库不存在: {repo_id}")
    return rec


@app.post("/api/repos")
def api_save_repo(body: RepoBody) -> dict[str, Any]:
    from devflow.code_repos import save_repo

    try:
        return save_repo(
            body.id,
            name=body.name,
            local_path=body.local_path,
            git_url=body.git_url,
            apps=body.apps,
            description=body.description,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/repos/{repo_id}")
def api_delete_repo(repo_id: str) -> dict[str, Any]:
    from devflow.code_repos import delete_repo

    if not delete_repo(repo_id):
        raise HTTPException(404, f"代码仓库不存在: {repo_id}")
    return {"deleted": repo_id}


@app.post("/api/sessions/{tid}/environment")
async def api_set_session_environment(tid: str, body: SessionEnvironmentBody) -> dict[str, Any]:
    """给会话（需求）绑定环境 + 代码仓库列表；可在流程开始前/未运行时调整。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    if _session_running(tid):
        raise HTTPException(409, "该会话正在推进中，请等当前流程结束或暂停后再切换环境")
    lock = _tid_lock(tid)
    async with lock:
        graph = build_graph_with_providers()
        vals = graph.get_state(_config(thread_id=tid)).values or {}
        req = dict(vals.get("requirement") or {})
        from devflow.env_binding import build_binding_patch, resolve_binding

        try:
            res = await asyncio.to_thread(
                resolve_binding,
                environment_id=body.environment_id,
                code_repos=[r.model_dump() for r in body.code_repos],
                project_root=str(req.get("project_root") or ""),
            )
        except ValueError as e:
            raise HTTPException(400, str(e))
        patch = build_binding_patch(res, req)
        await asyncio.to_thread(_apply_case_state_plain, graph, tid, patch)
    return {"environment_id": patch["environment_id"],
            "environment_doc": patch["environment_doc"],
            "code_repos": patch["code_repos"],
            "project_root": (patch.get("requirement") or req).get("project_root", "")}


def _apply_case_state_plain(graph: Any, tid: str, patch: dict[str, Any]) -> None:
    """update_state 写黑板 + 若停在终审门禁则恢复 interrupt（不推进节点）。"""
    graph.update_state(_config(thread_id=tid), patch)
    _rearm_review_interrupt(graph, tid)


# ═══════════════════════════════════════════════════════════════════
# 需求记事本（业务线 / 时间线 / 可选拷问对话与方案）
# ═══════════════════════════════════════════════════════════════════


@app.get("/api/notebooks")
def api_list_notebooks() -> dict[str, Any]:
    from devflow import notebooks as nb

    root = nb.resolve_root()
    return {"root": str(root), "lines": nb.list_lines(root=root)}


@app.post("/api/notebooks/lines")
def api_save_notebook_line(body: NotebookLineBody) -> dict[str, Any]:
    from devflow import notebooks as nb

    root = nb.resolve_root()
    try:
        if body.id.strip():
            line = nb.update_line(
                body.id, name=body.name, description=body.description, body=body.body, root=root
            )
        else:
            line = nb.save_line(
                "", name=body.name, description=body.description, body=body.body, root=root
            )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    return {"line": line, "root": str(root)}


@app.get("/api/notebooks/lines/{line_id}")
def api_get_notebook_line(line_id: str) -> dict[str, Any]:
    from devflow import notebooks as nb

    root = nb.resolve_root()
    try:
        return {"line": nb.get_line(line_id, root=root), "root": str(root)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.put("/api/notebooks/lines/{line_id}")
def api_update_notebook_line(line_id: str, body: NotebookLineBody) -> dict[str, Any]:
    from devflow import notebooks as nb

    root = nb.resolve_root()
    try:
        line = nb.update_line(
            line_id, name=body.name, description=body.description, body=body.body, root=root
        )
        return {"line": line, "root": str(root)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/notebooks/lines/{line_id}")
def api_delete_notebook_line(line_id: str) -> dict[str, Any]:
    from devflow import notebooks as nb

    if not nb.delete_line(line_id, root=nb.resolve_root()):
        raise HTTPException(404, f"业务线不存在: {line_id}")
    return {"deleted": line_id}


@app.post("/api/notebooks/lines/{line_id}/entries")
def api_create_notebook_entry(line_id: str, body: NotebookEntryBody) -> dict[str, Any]:
    from devflow import notebooks as nb

    root = nb.resolve_root()
    try:
        entry = nb.create_entry(
            line_id, title=body.title, note=body.note, change_type=body.change_type, root=root
        )
        return {"entry": entry}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.get("/api/notebooks/lines/{line_id}/entries/{entry_id}")
def api_get_notebook_entry(line_id: str, entry_id: str) -> dict[str, Any]:
    from devflow import notebooks as nb

    try:
        return {"entry": nb.get_entry(line_id, entry_id, root=nb.resolve_root())}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.put("/api/notebooks/lines/{line_id}/entries/{entry_id}")
def api_update_notebook_entry(line_id: str, entry_id: str, body: NotebookEntryUpdate) -> dict[str, Any]:
    from devflow import notebooks as nb

    try:
        entry = nb.update_entry(
            line_id,
            entry_id,
            title=body.title,
            note=body.note,
            change_type=body.change_type,
            plan=body.plan,
            root=nb.resolve_root(),
        )
        return {"entry": entry}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/notebooks/lines/{line_id}/entries/{entry_id}")
def api_delete_notebook_entry(line_id: str, entry_id: str) -> dict[str, Any]:
    from devflow import notebooks as nb

    if not nb.delete_entry(line_id, entry_id, root=nb.resolve_root()):
        raise HTTPException(404, f"需求条目不存在: {entry_id}")
    return {"deleted": entry_id}


@app.post("/api/notebooks/lines/{line_id}/entries/{entry_id}/chat")
async def api_notebook_entry_chat(line_id: str, entry_id: str, body: NotebookChatBody) -> dict[str, Any]:
    from devflow import notebooks as nb

    try:
        return await nb.chat_entry(line_id, entry_id, body.message, root=nb.resolve_root())
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"需求澄清对话失败：{e}")


@app.post("/api/notebooks/lines/{line_id}/entries/{entry_id}/plan")
async def api_notebook_entry_plan(line_id: str, entry_id: str) -> dict[str, Any]:
    from devflow import notebooks as nb

    try:
        return await nb.generate_plan(line_id, entry_id, root=nb.resolve_root())
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"方案生成失败：{e}")


# ═══════════════════════════════════════════════════════════════════
# 会话
# ═══════════════════════════════════════════════════════════════════


@app.post("/api/sessions")
def create_session(body: CreateSession) -> dict[str, Any]:
    tid = body.thread_id or f"w-{uuid.uuid4().hex[:8]}"
    if _thread_exists(tid):
        raise HTTPException(409, f"会话已存在: {tid}")
    graph = build_graph_with_providers()
    state = initial_state()
    state["artifact_dir"] = str(artifacts_dir_for(tid))
    if getattr(body, "artifacts_auto", None) is not None:
        state["artifacts_auto"] = bool(body.artifacts_auto)
    if getattr(body, "diagram_mode", None):
        raw_mode = str(body.diagram_mode).strip().lower()
        if raw_mode not in DIAGRAM_MODES:
            raise HTTPException(400, f"diagram_mode 非法: {body.diagram_mode}（可选 {' / '.join(DIAGRAM_MODES)}）")
        state["diagram_mode"] = normalize_diagram_mode(raw_mode)
    if body.set_fields:
        state["requirement"] = apply_assignments(state["requirement"], body.set_fields)
    if getattr(body, "set_env", None):
        # 测试环境档案预填（等价 CLI --set-env）：env_check 按它跑预检
        # （getattr：旧客户端 / 测试用的鸭子类型 body 可能没有这个字段）
        from devflow.testenv import apply_env_assignments

        state["env_profile"] = apply_env_assignments(state.get("env_profile"), body.set_env)
    from devflow.checklist.library import validate_rel_dir

    raw_businesses = getattr(body, "checklist_businesses", None) or []
    if raw_businesses:
        picked: list[str] = []
        for raw in raw_businesses:
            rel = validate_rel_dir(str(raw))
            if not rel:
                raise HTTPException(400, f"checklist_businesses 含非法业务目录: {raw}")
            if rel not in picked:
                picked.append(rel)
        state["checklist_selected"] = picked
    env_id = str(getattr(body, "environment_id", "") or "").strip()
    repo_bindings = getattr(body, "code_repos", None) or []
    if env_id or repo_bindings:
        from devflow.env_binding import build_binding_patch, resolve_binding

        try:
            res = resolve_binding(
                environment_id=env_id,
                code_repos=[r.model_dump() if hasattr(r, "model_dump") else dict(r) for r in repo_bindings],
                project_root=str(state["requirement"].get("project_root") or ""),
            )
        except ValueError as e:
            raise HTTPException(400, str(e))
        state.update(build_binding_patch(res, state.get("requirement")))
    notebook_ref = str(getattr(body, "notebook_ref", "") or "").strip()
    notebook_text = ""
    if notebook_ref:
        from devflow import notebooks as nb

        try:
            entry, notebook_text = nb.resolve_ref_content(notebook_ref)
            nb.link_session(entry["line_id"], entry["id"], tid)
        except (ValueError, FileNotFoundError) as e:
            raise HTTPException(400, str(e))
    # 只写初始 checkpoint，不跑任何节点（省一次空澄清 LLM 调用）；
    # 首条用户消息经由 POST /messages 推进 compress → clarify_extract
    graph.update_state(_config(thread_id=tid), state)
    return {"thread_id": tid, "stage": "clarify", "notebook_text": notebook_text}


def _session_title(vals: dict[str, Any]) -> str:
    """会话展示名的确定性优先级：
    state.session_title（澄清阶段 LLM 起名）→ project_context 截断 → 首条用户消息（调用方兜底）。
    """
    t = str(vals.get("session_title") or "").strip()
    if t:
        return t
    req = vals.get("requirement") or {}
    ctx = str(req.get("project_context") or "").strip()
    if ctx:
        return ctx[:30]
    return ""


def _gate_from_next(next_nodes: list[str] | tuple[str, ...]) -> str | None:
    if "requirement_review" in next_nodes:
        return "requirement_review"
    if "review" in next_nodes:
        return "human_review"
    return None


def _session_status(*, running: bool, gate: str | None, stage: str,
                    next_nodes: list[str] | tuple[str, ...], resumable: bool) -> str:
    if running:
        return "running"
    if gate:
        return "waiting_gate"
    if stage == "done" and not next_nodes:
        return "done"
    if resumable:
        return "resumable"
    return "active"


def _checkpoint_iso(checkpoint_id: str) -> str:
    """checkpoint_id 是时间有序 UUID；解析失败时返回空串（前端只隐藏时间）。"""
    try:
        from datetime import datetime, timezone
        import uuid

        u = uuid.UUID(str(checkpoint_id))
        if u.version == 6:
            # UUIDv6：前 48 位 + version 后 12 位拼成 60 位时间戳（3.12 的 .time 对 v6 不可靠）
            h = u.hex
            ticks = int(h[:12] + h[13:16], 16)
        else:
            ticks = u.time
        unix_ms = (ticks - 0x01B21DD213814000) // 10000
        return datetime.fromtimestamp(unix_ms / 1000, tz=timezone.utc).isoformat()
    except Exception:
        return ""


def _env_name_from_doc(env_id: str, doc: str) -> str:
    if not env_id:
        return ""
    try:
        from devflow.environments import _parse_frontmatter, normalize_meta

        meta, _ = _parse_frontmatter(doc)
        return str(normalize_meta(meta, fallback_name=env_id)["name"])
    except Exception:
        return env_id


def _binding_summary(vals: dict[str, Any]) -> dict[str, Any]:
    env_id = str(vals.get("environment_id") or "")
    env_doc = str(vals.get("environment_doc") or "")
    repos = []
    for r in vals.get("code_repos") or []:
        if not isinstance(r, dict):
            continue
        repos.append({
            "repo_id": r.get("repo_id", ""),
            "name": r.get("name") or r.get("repo_id", ""),
            "source": r.get("source", ""),
            "branch": r.get("branch", ""),
        })
    return {
        "environment_id": env_id,
        "environment_name": _env_name_from_doc(env_id, env_doc) if env_id else "",
        "code_repos": repos,
    }


@app.get("/api/sessions")
def list_sessions() -> list[dict[str, Any]]:
    """会话列表：thread_id + 标题（需求名 → 背景摘要 → 首条用户消息）+ 阶段 + 状态/门禁 + 环境绑定。按最近活动排序。"""
    conn = _get_sqlite_conn()
    try:
        with checkpoint_lock():
            rows = conn.execute(
                "SELECT thread_id, MAX(checkpoint_id) FROM checkpoints GROUP BY thread_id"
            ).fetchall()
    except Exception:
        rows = []
    # checkpoint_id 是时间有序 UUID，字符串序即时间序
    rows.sort(key=lambda r: str(r[1] or ""), reverse=True)
    graph = build_graph_with_providers()
    out: list[dict[str, Any]] = []
    for tid, latest_ckpt in rows:
        running = _session_running(tid)
        entry: dict[str, Any] = {
            "thread_id": tid, "title": "", "stage": "clarify", "has_graph": False,
            "running": running, "last_seq": _bus(tid).seq,
            "status": "running" if running else "active", "gate": None,
            "updated_at": _checkpoint_iso(latest_ckpt),
            "environment_id": "", "environment_name": "", "code_repos": [],
        }
        try:
            snap = graph.get_state(_config(thread_id=tid))
            vals = snap.values or {}
            next_nodes = list(snap.next or [])
            stage = vals.get("current_stage", "clarify")
            entry["stage"] = stage
            entry["has_graph"] = bool(vals.get("logic_graph"))
            entry["title"] = _session_title(vals)
            if not entry["title"]:
                for m in vals.get("messages") or []:
                    mtype = getattr(m, "type", None) or (m.get("type") if isinstance(m, dict) else "")
                    if mtype == "human":
                        content = str(getattr(m, "content", "") or (m.get("content") if isinstance(m, dict) else ""))
                        entry["title"] = content.strip().splitlines()[0][:60] if content.strip() else ""
                        break
            gate = _gate_from_next(next_nodes)
            snap_tasks = list(getattr(snap, "tasks", ()) or ())
            resumable = (
                bool(snap_tasks) and gate is None
                and bool(vals.get("messages")) and not running
            )
            entry["gate"] = gate
            entry["status"] = _session_status(
                running=running, gate=gate, stage=stage,
                next_nodes=next_nodes, resumable=resumable,
            )
            entry.update(_binding_summary(vals))
        except Exception:
            pass
        out.append(entry)
    return out


@app.get("/api/sessions/{tid}")
def session_state(tid: str) -> dict[str, Any]:
    """会话快照：values + next（挂起节点，用于前端恢复门禁 UI）。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    graph = build_graph_with_providers()
    try:
        snap = graph.get_state(_config(thread_id=tid))
    except Exception as e:
        raise HTTPException(404, f"会话不存在或读取失败: {e}")
    bus = _bus(tid)
    snap_tasks = list(getattr(snap, "tasks", ()) or ())
    gate_wait = any(getattr(t, "interrupts", None) for t in snap_tasks)
    resumable = (bool(snap_tasks) and not gate_wait
                 and bool((snap.values or {}).get("messages"))
                 and not _session_running(tid))
    return {
        "thread_id": tid,
        "stage": (snap.values or {}).get("current_stage", "clarify"),
        "next": list(snap.next or []),
        "values": _serialize_state(snap.values),
        "running": _session_running(tid),
        "resumable": resumable,  # 停在半途（用户终止的暂停态）：前端恢复「⏵ 继续」
        "last_seq": bus.seq,
    }


@app.get("/api/sessions/{tid}/history")
def session_history(tid: str) -> dict[str, Any]:
    """回退锚点清单（新→旧）：每条 = 一次节点落盘的检查点。

    前端用它给对话流里的步骤分隔线/产物卡挂「从此步重来」入口。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    graph = build_graph_with_providers()
    try:
        return {"steps": list_steps(graph, tid), "running": _session_running(tid)}
    except Exception as e:
        raise HTTPException(500, f"读取检查点历史失败: {e}")


class RevertBody(BaseModel):
    checkpoint_id: str
    fields: dict[str, Any] | None = None  # 需求就地编辑（dot-path → 值），随回退生效


@app.post("/api/sessions/{tid}/revert")
async def revert_session(tid: str, body: RevertBody) -> dict[str, Any]:
    """回退到某步骤（节点刚落盘的检查点）并自动续跑下游。

    时序：先开新分支（清下游字段 / 可选改需求 / 跨落盘点还原备份文件），
    再从新分支 tip 以 stream(None) 推进——进度走 GET /events 订阅。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    if _session_running(tid):
        raise HTTPException(409, "该会话正在推进中，请等当前流程结束或暂停后再回退")
    graph = build_graph_with_providers()
    try:
        info = revert_thread(graph, tid, body.checkpoint_id, fields=body.fields)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"回退失败: {e}")
    started = await start_run(tid, None)  # 从新分支 tip 续跑；轮末锚点会立即 stream_end
    return {**info, "run": started}


@app.get("/api/sessions/{tid}/requirement-review")
def requirement_review_payload_endpoint(tid: str) -> dict[str, Any]:
    """制图前需求确认门禁载荷：与 requirement_review 节点同源重算（读 state.requirement）。

    interrupt 载荷不落 checkpoint，会话恢复时前端用它重放确认卡；
    pending=true 表示门禁仍在等待确认。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    graph = build_graph_with_providers()
    try:
        snap = graph.get_state(_config(thread_id=tid))
    except Exception as e:
        raise HTTPException(404, f"会话不存在或读取失败: {e}")
    vals = snap.values or {}
    from devflow.nodes import requirement_review_payload

    return {
        **requirement_review_payload(vals),
        "pending": "requirement_review" in list(snap.next or []),
    }


def _serialize_state(values: Any) -> dict[str, Any]:
    """checkpoint values → JSON-safe dict（messages 转 {id, type, content}）。

    带上消息 id：前端把对话气泡锚到回退步骤（最早包含该 id 的检查点）。
    """
    if not isinstance(values, dict):
        return {"raw": str(values)}
    out: dict[str, Any] = {}
    for k, v in values.items():
        if k == "messages" and isinstance(v, list):
            out[k] = [
                {
                    "id": getattr(m, "id", None),
                    "type": getattr(m, "type", "message"),
                    "content": str(getattr(m, "content", "")),
                }
                for m in v
            ]
        elif isinstance(v, dict):
            out[k] = _serialize_state(v)
        elif isinstance(v, list):
            out[k] = [_serialize_state(i) if isinstance(i, dict) else i for i in v]
        else:
            out[k] = v
    return out


@app.delete("/api/sessions/{tid}")
def delete_session(tid: str) -> dict[str, Any]:
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    if _session_running(tid):
        raise HTTPException(409, "会话正在推进中，先等流程暂停再删除")
    checkpoint_delete_thread(tid)
    _clear_run_mark(tid)
    _buses.pop(tid, None)
    return {"deleted": tid}


class BatchDeleteBody(BaseModel):
    thread_ids: list[str]


@app.post("/api/sessions/batch-delete")
def batch_delete_sessions(body: BatchDeleteBody) -> dict[str, Any]:
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    for tid in body.thread_ids:
        if not _thread_exists(tid):
            failed.append({"thread_id": tid, "error": "会话不存在"})
            continue
        if _session_running(tid):
            failed.append({"thread_id": tid, "error": "正在推进中"})
            continue
        checkpoint_delete_thread(tid)
        _clear_run_mark(tid)
        _buses.pop(tid, None)
        deleted.append(tid)
    return {"deleted": deleted, "failed": failed}


# ═══════════════════════════════════════════════════════════════════
# 文档解析（Web 端 from-doc 等价能力）
# ═══════════════════════════════════════════════════════════════════


@app.post("/api/doc/extract")
async def extract_doc(file: UploadFile = File(...)) -> dict[str, Any]:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".docx", ".txt", ".md"):
        raise HTTPException(415, f"不支持的格式 {suffix}（仅 .docx / .txt / .md）")
    data = await file.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "文件超过 5MB 上限")
    import tempfile

    fd, tmp_path = tempfile.mkstemp(suffix=suffix)
    try:
        with __import__("os").fdopen(fd, "wb") as f:
            f.write(data)
        text = read_doc(tmp_path)
    finally:
        Path(tmp_path).unlink(missing_ok=True)
    return {"name": file.filename, "chars": len(text), "text": text}


# ═══════════════════════════════════════════════════════════════════
# 配置自检
# ═══════════════════════════════════════════════════════════════════


@app.get("/api/health")
def health() -> dict[str, Any]:
    db_path = settings.CHECKPOINT_SQLITE_PATH
    return {
        "llm": {
            "backend": "agent",
            "mock_fallback": settings.LLM_USE_MOCK_FALLBACK,
        },
        "providers": {
            "mode": "mock" if __import__("os").getenv("DEVFLOW_PROVIDERS", "agent") == "mock"
            else "agent",
        },
        "agents": {
            "active": settings.AGENT_NAME,
            "model": settings.AGENT_MODEL,
            "permission_mode": settings.AGENT_PERMISSION_MODE,
            "output_dir": settings.AGENT_OUTPUT_DIR,
        },
        "checkpoint_db": {"path": str(db_path), "exists": db_path.exists()},
    }


# ═══════════════════════════════════════════════════════════════════
# 导出（CLI export 的 Web 等价）
# ═══════════════════════════════════════════════════════════════════


_DOC_EXPORT_MAP = {
    "summary": "SUMMARY.md",
    "spec": "SPEC.md",
    "cases": "CASES.md",
    "tasks": "TASKS.md",
}


def _filtered_export_vals(
    vals: dict[str, Any], *, adopted_only: bool, case_ids: str
) -> tuple[dict[str, Any], bool, list[str]]:
    """按采纳筛选导出用例：case_ids 优先 > adopted_only 用 state.adopted_cases。

    返回 (vals, filtered, selected_ids)；未请求筛选时原样返回。
    """
    selected: list[str] | None = None
    raw_ids = [x.strip() for x in str(case_ids or "").split(",") if x.strip()]
    if raw_ids:
        selected = raw_ids
    elif adopted_only:
        selected = [str(x) for x in (vals.get("adopted_cases") or []) if str(x).strip()]
    if selected is None:
        return vals, False, []
    wanted = set(selected)
    report = dict(vals.get("test_report") or {})
    cases = [c for c in (report.get("test_cases") or []) if isinstance(c, dict)]
    report["test_cases"] = [
        c for c in cases
        if str(c.get("case_id") or c.get("test_symbol") or "") in wanted
    ]
    return {**vals, "test_report": report}, True, selected


@app.get("/api/sessions/{tid}/docs")
def session_docs(tid: str) -> dict[str, Any]:
    """任务详情交付文档预览：强制同步一次（显式查看，仍保留人改过的文档），返回四份正文。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    graph = build_graph_with_providers()
    vals = graph.get_state(_config(thread_id=tid)).values or {}
    try:
        sync_artifacts(tid, vals, force=True)
    except Exception:  # noqa: BLE001
        logger.warning("同步交付文档失败 tid=%s", tid, exc_info=True)
    docs_dir = artifacts_dir_for(tid, vals)
    docs: list[dict[str, Any]] = []
    for key, label, filename in _DOC_PREVIEW_META:
        path = docs_dir / filename
        exists = path.is_file()
        docs.append({
            "key": key,
            "label": label,
            "filename": filename,
            "exists": exists,
            "content": path.read_text(encoding="utf-8", errors="replace") if exists else "",
        })
    return {"thread_id": tid, "dir": str(docs_dir), "docs": docs}


_DOC_PREVIEW_META = (
    ("summary", "老板摘要", "SUMMARY.md"),
    ("spec", "设计方案", "SPEC.md"),
    ("cases", "测试用例", "CASES.md"),
    ("tasks", "任务清单", "TASKS.md"),
)


@app.get("/api/sessions/{tid}/export")
def export_session(
    tid: str,
    format: str = "md",
    adopted_only: bool = False,
    case_ids: str = "",
) -> Any:
    """导出：md/json/scripts/docs/summary/spec/cases/tasks/csv。

    adopted_only=1 或 case_ids=TC-001,TC-003 时，json/md/csv/cases 仅导出选中用例。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    graph = build_graph_with_providers()
    vals = graph.get_state(_config(thread_id=tid)).values or {}
    filtered_vals, filtered, _selected = _filtered_export_vals(
        vals, adopted_only=adopted_only, case_ids=case_ids
    )
    if format == "json":
        return _serialize_state(filtered_vals if filtered else vals)  # FastAPI 自动 JSON 化
    if format == "csv":
        from devflow.auto_run import cases_to_csv

        cases = [c for c in ((filtered_vals.get("test_report") or {}).get("test_cases") or [])
                 if isinstance(c, dict)]
        return _download(
            cases_to_csv(cases),
            filename=f"casecraft-tests-{tid}.csv",
            media_type="text/csv",
        )
    if format == "md":
        return _download(_build_export_md(filtered_vals if filtered else vals),
                         filename=f"casecraft-{tid}.md", media_type="text/markdown")
    if format in _DOC_EXPORT_MAP or format == "docs":
        # 显式导出：即使关掉自动同步也生成/刷新文档（仍不覆盖人改过的文档）
        if format == "cases" and filtered:
            from devflow.artifacts_docs import render_cases

            return _download(render_cases(tid, filtered_vals),
                             filename=f"casecraft-cases-{tid}.md", media_type="text/markdown")
        sync_artifacts(tid, vals, force=True)
        docs_dir = artifacts_dir_for(tid, vals)
        if format == "docs":
            data = docs_bundle_zip(tid, vals, docs_dir=docs_dir)
            if data is None:
                raise HTTPException(404, "尚未生成交付文档（SUMMARY / SPEC / CASES / TASKS）")
            from urllib.parse import quote

            filename = f"casecraft-docs-{tid}.zip"
            return StreamingResponse(
                iter([data]),
                media_type="application/zip",
                headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
            )
        filename = _DOC_EXPORT_MAP[format]
        path = docs_dir / filename
        if not path.is_file():
            raise HTTPException(404, f"尚未生成交付文档: {filename}")
        return _download(path.read_text(encoding="utf-8"),
                         filename=f"casecraft-{format}-{tid}.md", media_type="text/markdown")
    if format == "scripts":
        # 自动化测试脚本包（pytest 套件 + 平台运行器 + README）：远程环境带走执行
        import io
        import zipfile
        from urllib.parse import quote

        scripts = vals.get("test_scripts") or {}
        sdir = Path(str(scripts.get("dir") or ""))
        if not scripts.get("generated") or not sdir.is_dir():
            raise HTTPException(404, "本会话没有可下载的自动化脚本（未生成或已清理）")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(sdir.rglob("*")):
                if f.is_file():
                    zf.write(f, arcname=f"scripts/{f.relative_to(sdir).as_posix()}")
        filename = f"casecraft-scripts-{tid}.zip"
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
        )
    md = _build_export_md(filtered_vals if filtered else vals)
    return _download(md, filename=f"devflow-{tid}.md", media_type="text/markdown")


def _download(text: str, *, filename: str, media_type: str) -> StreamingResponse:
    from urllib.parse import quote

    return StreamingResponse(
        iter([text.encode("utf-8")]),
        media_type=f"{media_type}; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


def _build_export_md(vals: dict[str, Any]) -> str:
    req = vals.get("requirement") or {}
    graph = vals.get("logic_graph") or {}
    changes = vals.get("code_changes") or []
    report = vals.get("test_report") or {}
    lines: list[str] = [f"# DevFlow 产物导出 · {vals.get('current_stage', '?')}", ""]

    lines += ["## 需求清单", ""]
    for k, v in req.items():
        if v in (None, "", [], {}):
            continue
        lines.append(f"- **{k}**: `{json.dumps(v, ensure_ascii=False)}`")

    if graph:
        lines += ["", "## 逻辑图", "", f"graph_id: `{graph.get('graph_id', '?')}`", "", "```mermaid",
                  graph.get("mermaid_source", ""), "```"]
    if changes:
        lines += ["", "## 代码变更", ""]
        for ch in changes:
            lines.append(f"### {ch.get('file_path')} [{ch.get('action')}]")
            lines += ["```diff", ch.get("diff", ""), "```"]
    if report:
        run = report.get("run") or {}
        cases = report.get("test_cases") or []
        report_features = [
            f for f in (report.get("features") or []) if isinstance(f, dict)
        ]
        lines += ["", "## 测试用例文档", ""]

        # ── 总文档：概述 + 公共口径（方法论来自 doc-based/functional testcase-generator skills）──
        if report.get("overview"):
            lines += [report["overview"], ""]
        lines += [
            f"用例总数：{len(cases)}"
            f"（passed={run.get('passed', 0)} failed={run.get('failed', 0)}）",
            "- 优先级口径：P0 核心路径与关键校验 · P1 边界与重要异常 · P2 次要异常与体验",
            "- 类型口径：正向 / 反向 / 边界值 / 等价类 / 状态流转 / 场景法 / 性能 / 安全",
            "",
        ]

        if report_features:
            # ── feature 拆分模式：按功能点分章节（report.features 是权威结构）──
            from devflow.feature_split import render_test_design_plan

            lines += [
                "## 测试设计计划（test-design-plan）", "",
                render_test_design_plan(report_features, vals.get("requirement") or {}),
                "",
            ]
            for gi, feat in enumerate(report_features, start=1):
                fid = str(feat.get("feature_id") or f"F{gi}")
                fname = str(feat.get("name") or fid)
                feat_cases = [c for c in cases if str(c.get("feature_id") or "") == fid]
                lines += [f"### 3.{gi} {fid} {fname}", ""]
                if feat.get("description"):
                    lines += [str(feat["description"]), ""]
                if feat.get("target_modules"):
                    lines += [f"模块：{'、'.join(str(m) for m in feat['target_modules'])}", ""]
                if not feat_cases:
                    lines += ["（本功能点无用例——见质量自检中的遗留缺口）", ""]
                    continue
                lines += [
                    "| 标识 | 层级 | 优先级 | 类型 | 标题 | 前置 | 步骤 | 预期 | 依据 | 来源 |",
                    "|---|---|---|---|---|---|---|---|---|---|",
                ]
                for c in feat_cases:
                    cells = [str(c.get(k, "") or "").replace("|", "\\|").replace("\n", " ")
                             for k in ("case_id", "tier", "priority", "case_type", "title",
                                       "precondition", "steps", "expected", "rationale")]
                    cells.append("人工" if c.get("origin") == "manual" else "AI")
                    lines.append("| " + " | ".join(cells) + " |")
                lines.append("")
            known_fids = {str(f.get("feature_id") or "") for f in report_features}
            orphans = [c for c in cases if str(c.get("feature_id") or "") not in known_fids]
            if orphans:
                lines += ["### 3.x 未归属用例（异常，应回炉）", "",
                          "| 标识 | 优先级 | 类型 | 标题 |",
                          "|---|---|---|---|"]
                for c in orphans:
                    cells = [str(c.get(k, "") or "").replace("|", "\\|").replace("\n", " ")
                             for k in ("case_id", "priority", "case_type", "title")]
                    lines.append("| " + " | ".join(cells) + " |")
                lines.append("")
        else:
            # ── 单次整单模式：按所属模块分组（原有结构）──
            groups: dict[str, list[dict[str, Any]]] = {}
            for c in cases:
                groups.setdefault(str(c.get("target") or "通用"), []).append(c)
            for gi, (mod, mod_cases) in enumerate(groups.items(), start=1):
                lines += [f"### 2.{gi} {mod}", "",
                          "| 标识 | 层级 | 优先级 | 类型 | 标题 | 前置 | 步骤 | 预期 | 依据 | 来源 |",
                          "|---|---|---|---|---|---|---|---|---|---|"]
                for c in mod_cases:
                    cells = [str(c.get(k, "") or "").replace("|", "\\|").replace("\n", " ")
                             for k in ("case_id", "tier", "priority", "case_type", "title",
                                       "precondition", "steps", "expected", "rationale")]
                    cells.append("人工" if c.get("origin") == "manual" else "AI")
                    lines.append("| " + " | ".join(cells) + " |")
                lines.append("")

        # ── 质量自检结论 ──
        checks = report.get("self_check") or []
        if checks:
            lines += ["### 质量自检", ""]
            lines += [f"- {s}" for s in checks]
            lines.append("")
    scripts = vals.get("test_scripts") or {}
    if scripts:
        lines += ["", "## 自动化测试脚本", ""]
        if scripts.get("generated"):
            lines += [
                f"- 目录：`{scripts.get('dir')}`",
                f"- 文件：{len(scripts.get('files') or [])} 个"
                "（test_generated.py / conftest.py / run_tests.bat / run_tests.sh / README.md）",
                "- 运行：Windows 执行 `run_tests.bat`；Linux / macOS 执行 `run_tests.sh`",
            ]
            notes = scripts.get("notes") or []
            if notes:
                lines += ["- 生成备注："] + [f"  - {n}" for n in notes]
        else:
            lines += [f"- 未生成：{scripts.get('reason') or scripts.get('error') or '未知原因'}"]
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════
# Checklist 库：树浏览 + 用例沉淀（distill 预览 → commit 落盘）
# ═══════════════════════════════════════════════════════════════════


@app.get("/api/sessions/{tid}/checklist-tree")
def checklist_tree_api(tid: str) -> dict[str, Any]:
    """库全树（业务/子业务、描述、条目数）。按会话的 project_root 解析库根，
    供沉淀弹窗选择业务类型；库未创建时返回空树（前端可新建业务）。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    graph = build_graph_with_providers()
    vals = graph.get_state(_config(thread_id=tid)).values or {}
    from devflow.checklist.library import checklist_tree, resolve_root

    req = vals.get("requirement") or {}
    root = resolve_root(str(req.get("project_root") or ""))
    return {"root": str(root), "tree": checklist_tree(root)}


@app.get("/api/library")
def library_api(project_root: str = "", library_root: str = "") -> dict[str, Any]:
    """独立浏览页数据源（非会话）：库全树 + 正文分节。

    `library_root` 显式指定库根时直接使用（可覆盖 env 优先级，便于按项目浏览）；
    否则按 `project_root` 走 resolve_root 解析。路径不存在返回空树（空库合法）。
    """
    from devflow.checklist.library import library_view, resolve_root

    explicit = library_root.strip()
    root = Path(explicit).expanduser() if explicit else resolve_root(project_root.strip())
    return {"root": str(root), "exists": root.is_dir(), "tree": library_view(root)}


@app.get("/api/library/node")
def library_node_api(rel_dir: str, project_root: str = "", library_root: str = "") -> dict[str, Any]:
    """单节点文档视图（清单路由门禁「预览」等按需取用，正文分节含 items）。

    库根解析与 /api/library 一致；rel 非法或 scenario.md 缺失返回 404。
    """
    from devflow.checklist.library import library_node, resolve_root

    explicit = library_root.strip()
    root = Path(explicit).expanduser() if explicit else resolve_root(project_root.strip())
    rel = rel_dir.strip()
    node = library_node(root, rel)
    if node is None:
        raise HTTPException(status_code=404, detail=f"未找到该业务的清单：{rel}")
    return node


@app.get("/api/library/roots")
def library_roots() -> dict[str, Any]:
    """已知 project_root 去重列表（取自最近会话），供浏览页快速切换库根。"""
    from devflow.checklist.library import resolve_root

    conn = _get_sqlite_conn()
    try:
        with checkpoint_lock():
            rows = conn.execute(
                "SELECT thread_id, MAX(checkpoint_id) FROM checkpoints GROUP BY thread_id"
            ).fetchall()
    except Exception:
        rows = []
    rows.sort(key=lambda r: str(r[1] or ""), reverse=True)
    graph = build_graph_with_providers()
    roots: list[str] = []
    for tid, _ in rows[:50]:
        try:
            vals = graph.get_state(_config(thread_id=tid)).values or {}
            pr = str((vals.get("requirement") or {}).get("project_root") or "").strip()
            if pr and pr not in roots:
                roots.append(pr)
        except Exception:
            continue
    return {"default": str(resolve_root("")), "roots": roots}


class DistillRequest(BaseModel):
    # 用户标记的业务类型：rel_dir 必填（已有业务或新建英文目录名）
    business: dict[str, Any] | None = None
    case_ids: list[str] = []       # 勾选的有效用例；空 = 全部（仅 source=cases 时生效）
    source: str = "cases"          # cases=会话用例归纳 / manual=手写清单规范化
    text: str = ""                 # source=manual 时的手写原文（markdown）


class DistillCommit(BaseModel):
    rel_dir: str
    scenario_md: str
    checklist_md: str


def _session_test_cases(tid: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """从 checkpoint 读会话用例与 requirement（distill 数据源）。"""
    graph = build_graph_with_providers()
    vals = graph.get_state(_config(thread_id=tid)).values or {}
    report = vals.get("test_report") or {}
    cases = [c for c in (report.get("test_cases") or []) if isinstance(c, dict)]
    return cases, vals.get("requirement") or {}


async def _distill_preview(
    tid: str,
    business: dict[str, Any] | None,
    *,
    cases: list[dict[str, Any]] | None = None,
    doc_text: str | None = None,
    source_label: str = "",
) -> dict[str, Any]:
    """归纳预览（不落盘）：会话维度包装 distill_preview_core，错误转 HTTP 语义。

    数据源除本会话用例/手写外，还有无会话的用例库勾选（/api/library/distill 走核心）。
    """
    from devflow.checklist.distill import distill_preview_core

    req = build_graph_with_providers().get_state(_config(thread_id=tid)).values.get("requirement") or {}
    try:
        return await distill_preview_core(
            cases or [], business,
            doc_text=doc_text,
            project_root=str(req.get("project_root") or ""),
            source_label=source_label,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"清单归纳失败：{e}")


@app.post("/api/sessions/{tid}/checklist/distill")
async def distill_checklist(tid: str, body: DistillRequest) -> dict[str, Any]:
    """有效用例（或手写原文）→ LLM 归纳为 scenario.md/checklist.md 预览（不落盘）。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    if body.source == "manual":
        if not body.text.strip():
            raise HTTPException(400, "手写清单内容为空")
        return await _distill_preview(
            tid, body.business, doc_text=body.text, source_label=tid
        )
    cases, _ = _session_test_cases(tid)
    if not cases:
        raise HTTPException(400, "该会话没有可沉淀的测试用例")
    if body.case_ids:
        wanted = set(body.case_ids)
        cases = [c for c in cases if c.get("case_id") in wanted]
        if not cases:
            raise HTTPException(400, "勾选的用例 ID 均不存在")
    return await _distill_preview(tid, body.business, cases=cases, source_label=tid)


@app.post("/api/sessions/{tid}/checklist/import")
async def import_checklist(
    tid: str,
    file: UploadFile = File(...),
    rel_dir: str = Form(""),
    name: str = Form(""),
    description: str = Form(""),
) -> dict[str, Any]:
    """上传清单文档（wiki 页面 / 验收清单 / 用例文档）→ AI 按库规范归纳入库预览。

    落盘复用 /checklist/commit；溯源记 "import:<文件名>"，与沉淀来源区分。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".docx", ".txt", ".md"):
        raise HTTPException(415, f"不支持的格式 {suffix}（仅 .docx / .txt / .md）")
    data = await file.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "文件超过 5MB 上限")
    import tempfile

    fd, tmp_path = tempfile.mkstemp(suffix=suffix)
    try:
        with __import__("os").fdopen(fd, "wb") as f:
            f.write(data)
        text = read_doc(tmp_path)
    finally:
        Path(tmp_path).unlink(missing_ok=True)
    if not text.strip():
        raise HTTPException(400, "文档解析结果为空，无法归纳")
    return await _distill_preview(
        tid,
        {"rel_dir": rel_dir, "name": name, "description": description},
        doc_text=text,
        source_label=f"import:{Path(file.filename or 'doc').name}",
    )


@app.post("/api/sessions/{tid}/checklist/commit")
def commit_checklist(tid: str, body: DistillCommit) -> dict[str, Any]:
    """确认后的预览写入库（覆盖写；merge 已在 distill 预览环节完成）。"""
    graph = build_graph_with_providers()
    vals = graph.get_state(_config(thread_id=tid)).values or {}
    req = vals.get("requirement") or {}
    return _commit_checklist_core(
        body.rel_dir, body.scenario_md, body.checklist_md, str(req.get("project_root") or "")
    )


def _commit_checklist_core(
    rel_dir_raw: str, scenario_md: str, checklist_md: str, project_root: str
) -> dict[str, Any]:
    """清单落库共用核心：会话沉淀（/sessions/{tid}/checklist/commit）与
    无会话独立沉淀（/api/library/commit）同走此处。"""
    rel_dir = validate_rel_dir(rel_dir_raw)
    if not rel_dir:
        raise HTTPException(400, f"非法的业务目录名: {rel_dir_raw!r}")
    if not scenario_md.strip() or not checklist_md.strip():
        raise HTTPException(400, "scenario.md / checklist.md 内容为空")
    from devflow.checklist.library import resolve_root, write_checklist

    root = resolve_root(project_root)
    target = write_checklist(root, rel_dir, scenario_md, checklist_md)
    return {"written": [str(target / "scenario.md"), str(target / "checklist.md")], "root": str(root)}


class RunbookDistillRequest(BaseModel):
    rel_dir: str
    env_id: str = ""


class RunbookCommit(BaseModel):
    rel_dir: str
    env_id: str
    runbook_md: str


@app.post("/api/sessions/{tid}/runbook/distill")
async def distill_runbook_api(tid: str, body: RunbookDistillRequest) -> dict[str, Any]:
    """验收通过且有真实执行记录的会话 → runbook 草稿预览（不落盘，全部步骤 unverified）。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    vals = build_graph_with_providers().get_state(_config(thread_id=tid)).values or {}
    env_id = body.env_id.strip() or str(vals.get("environment_id") or "").strip()
    if not env_id:
        raise HTTPException(400, "会话未绑定环境，无法确定 runbook 的环境文件")
    from devflow.runbook_distill import distill_runbook

    try:
        return await distill_runbook(vals, tid, body.rel_dir, env_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"业务线路归纳失败：{e}")


@app.post("/api/sessions/{tid}/runbook/commit")
def commit_runbook_api(tid: str, body: RunbookCommit) -> dict[str, Any]:
    """用户确认后的 runbook 预览落盘（写盘前校验无证据的 thread 步骤直接拒收）。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    vals = build_graph_with_providers().get_state(_config(thread_id=tid)).values or {}
    req = vals.get("requirement") or {}
    from devflow.checklist.library import resolve_root
    from devflow.runbook import write_runbook

    root = resolve_root(str(req.get("project_root") or ""))
    try:
        path = write_runbook(root, body.rel_dir, body.env_id, body.runbook_md)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"written": [str(path)], "root": str(root)}


# ═══════════════════════════════════════════════════════════════════
# 采纳用例库（跨会话资产）：列表 / 删除 / 导入 + 独立沉淀（无会话）
# ═══════════════════════════════════════════════════════════════════


@app.get("/api/case-library")
def case_library(keyword: str = "", thread: str = "") -> dict[str, Any]:
    """登记用例跨会话汇总（Web 用例库页签数据源；采纳即登记，见 case_library 模块）。"""
    from devflow.case_library import iter_threads, list_cases, resolve_root

    root = resolve_root()
    return {
        "root": str(root),
        "threads": iter_threads(root),
        "cases": list_cases(root, thread=thread or None, keyword=keyword or None),
    }


@app.delete("/api/case-library/threads/{tid}")
def case_library_delete_thread(tid: str) -> dict[str, Any]:
    """注销整个来源（某会话/某次导入的全部登记用例；不影响原会话 checkpoint）。"""
    from devflow.case_library import remove_cases

    out = remove_cases(thread=tid)
    if not out["removed"]:
        raise HTTPException(404, f"用例库中没有来源 {tid}")
    return out


@app.delete("/api/case-library/cases/{tid}/{case_id}")
def case_library_delete_case(tid: str, case_id: str) -> dict[str, Any]:
    """删除单条登记用例（只影响用例库，不动原会话的用例与采纳记录）。"""
    from devflow.case_library import remove_cases

    out = remove_cases(thread=tid, case_ids=[case_id])
    if not out["removed"]:
        raise HTTPException(404, f"未找到登记用例 {case_id}（来源 {tid}）")
    return out


@app.post("/api/case-library/import")
async def case_library_import(
    file: UploadFile = File(...), thread: str = Form("")
) -> dict[str, Any]:
    """导入外部用例文件登记入库：.csv（CaseCraft 导出格式）/ .json（用例数组或 test_report）。"""
    import tempfile

    from devflow.case_library import import_cases_file

    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".csv", ".json"):
        raise HTTPException(415, f"不支持的格式 {suffix}（仅 .csv / .json）")
    data = await file.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "文件超过 5MB 上限")
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name
    # 来源标签：显式 thread > 原始文件名（临时文件名不进溯源）
    label = (thread or "").strip() or f"imported-{Path(file.filename or '').stem}"
    try:
        return import_cases_file(tmp_path, thread_label=label)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


@app.post("/api/case-library/extract")
async def case_library_extract(
    file: UploadFile | None = File(None),
    text: str = Form(""),
) -> dict[str, Any]:
    """用户自己写的用例 → AI 一次性整段解析为结构化用例表格（不落盘）。

    输入二选一：上传 .docx/.txt/.md 文件，或直接粘贴文本（Excel 复制的表格、
    聊天记录、markdown 均可）。只整理不创作：LLM 只提取输入里真实存在的用例；
    mock 兜底/LLM 失败转 502（编造数据不能当解析结果），没解析出用例转 422。
    返回的 cases 由前端渲染成勾选表格，勾选子集经 /register 登记入库、
    经 /api/library/distill（直通 cases）归纳为清单。
    """
    import tempfile

    from devflow.case_extract import extract_cases

    content = ""
    if file is not None and (file.filename or "").strip():
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in (".docx", ".txt", ".md"):
            raise HTTPException(415, f"不支持的格式 {suffix}（仅 .docx / .txt / .md）")
        data = await file.read()
        if len(data) > 5 * 1024 * 1024:
            raise HTTPException(413, "文件超过 5MB 上限")
        fd, tmp_path = tempfile.mkstemp(suffix=suffix)
        try:
            with __import__("os").fdopen(fd, "wb") as f:
                f.write(data)
            content = read_doc(tmp_path)
        finally:
            Path(tmp_path).unlink(missing_ok=True)
    if not content.strip():
        content = text
    if not content.strip():
        raise HTTPException(400, "请粘贴用例内容或上传用例文件")
    try:
        cases, ok = await extract_cases(content)
    except Exception as e:  # noqa: BLE001 — LLM 结构化失败转 5xx 可见
        raise HTTPException(502, f"用例解析失败：{e}")
    if not ok:
        raise HTTPException(502, "AI 解析不可用（mock 兜底或调用失败），请检查 LLM 配置后重试")
    if not cases:
        raise HTTPException(
            422, "未从内容中解析出测试用例——请确认内容里有「操作步骤 + 预期结果」形态的用例"
        )
    return {"cases": cases, "count": len(cases), "chars": len(content)}


class CaseRegisterBody(BaseModel):
    """文本提取表格勾选子集 → 登记入用例库。"""

    thread_label: str = ""          # 来源标签（缺省 extracted-<日期>）
    cases: list[dict[str, Any]] = []


@app.post("/api/case-library/register")
def case_library_register(body: CaseRegisterBody) -> dict[str, Any]:
    """把勾选的结构化用例登记入用例库（collection）：无会话依赖，幂等覆盖。

    编号补齐：用户文档已有编号（case_id）保留；缺省 IMP-{i:03d}（与文件导入同
    规则）。用户自己写的用例 origin=manual（用例库列表标「人工」徽标）。
    """
    from devflow.case_library import register_cases as register_library_cases

    cases = [c for c in body.cases if isinstance(c, dict) and str(c.get("title") or "").strip()]
    if not cases:
        raise HTTPException(400, "没有可登记的用例（缺少标题字段）")
    for i, c in enumerate(cases, 1):
        if not str(c.get("case_id") or "").strip():
            c["case_id"] = f"IMP-{i:03d}"
        c.setdefault("origin", "manual")
    label = body.thread_label.strip()[:80] or f"extracted-{time.strftime('%Y%m%d')}"
    ids = [str(c["case_id"]) for c in cases]
    out = register_library_cases(label, cases, ids)
    return {"thread_id": label, "registered": out["registered"], "total": out["total"]}


class LibraryDistillBody(BaseModel):
    # 无会话独立沉淀：从用例库勾选的 (thread_id, case_id) 子集
    business: dict[str, Any] | None = None
    selections: list[dict[str, str]] = []
    project_root: str = ""
    # 直通用例（文本提取表格的勾选子集，无需先登记入库）；给定时忽略 selections
    cases: list[dict[str, Any]] = []
    source_label: str = ""


class LibraryCommitBody(BaseModel):
    rel_dir: str
    scenario_md: str
    checklist_md: str
    project_root: str = ""


@app.post("/api/library/distill")
async def library_distill(body: LibraryDistillBody) -> dict[str, Any]:
    """独立沉淀预览（不落盘）：用例库勾选子集或直通用例 → AI 归纳，不经澄清/用例生成流程。

    cases 非空时直接使用（文本提取表格的勾选子集，无需先登记入库）；
    否则按 selections 从用例库加载。两路都汇入 distill_preview_core。
    """
    from devflow.case_library import load_thread
    from devflow.checklist.distill import distill_preview_core

    direct = [
        dict(c) for c in body.cases
        if isinstance(c, dict) and str(c.get("title") or "").strip()
    ]
    if direct:
        picked = direct
        source_label = body.source_label.strip() or "extract"
    else:
        wanted = {
            (str(s.get("thread_id") or "").strip(), str(s.get("case_id") or "").strip())
            for s in body.selections if isinstance(s, dict)
        } - {("", "")}
        wanted = {(t, c) for t, c in wanted if t and c}
        if not wanted:
            raise HTTPException(400, "至少勾选一条用例库中的用例，或提供直通用例")
        picked: list[dict[str, Any]] = []
        by_thread = {t: {str(r.get("case_id") or ""): r for r in load_thread(t)} for t, _ in wanted}
        for t, cid in sorted(wanted):
            rec = by_thread[t].get(cid)
            if rec is not None:
                picked.append(rec)
        if not picked:
            raise HTTPException(400, "勾选的用例在用例库中均已不存在，请刷新后重选")
        source_label = body.source_label.strip() or "+".join(sorted({t for t, _ in wanted}))[:200]
    try:
        return await distill_preview_core(
            picked, body.business, project_root=body.project_root, source_label=source_label,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"清单归纳失败：{e}")


@app.post("/api/library/commit")
def library_commit(body: LibraryCommitBody) -> dict[str, Any]:
    """无会话的清单落库（预览来自 /api/library/distill）；root 按显式 project_root 或默认优先级。"""
    return _commit_checklist_core(body.rel_dir, body.scenario_md, body.checklist_md, body.project_root)


# ═══════════════════════════════════════════════════════════════════
# SSE 流（事件订阅）+ 推进入口（消息 / 门禁决策 / 回退）
# ═══════════════════════════════════════════════════════════════════


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


@app.get("/api/sessions/{tid}/events")
async def events_stream(tid: str, after: int = 0) -> StreamingResponse:
    """订阅会话进度（SSE）：回放缓冲 seq>after → 实时 tail 到 stream_end。

    断线重连带上次游标即可补齐丢失事件；浏览器关闭/换会话后回来同样适用。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    return StreamingResponse(
        _events_gen(_bus(tid), max(0, after)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _gate_resume(
    decision: str, comment: str = "", selected: str = "",
    fields: dict[str, Any] | None = None, answers: dict[str, str] | None = None,
) -> Command:
    """门禁决策 → Command(resume=...)。

    无附加信息时 resume 传裸字符串（兼容旧门禁）；带 comment/selected（清单
    路由勾选）/fields（需求确认就地修改）/answers（拆分问题回答）时传结构化
    dict，由各门禁节点自行解析。
    """
    sel_list = [s.strip() for s in selected.split(",") if s.strip()] if selected else None
    ans_map = {str(k): str(v) for k, v in (answers or {}).items() if str(v).strip()} or None
    if comment or sel_list or fields or ans_map:
        payload: dict[str, Any] = {"decision": decision}
        if comment:
            payload["comment"] = comment
        if sel_list:
            payload["selected"] = sel_list
        if fields:
            payload["fields"] = fields
        if ans_map:
            payload["answers"] = ans_map
        return Command(resume=payload)
    return Command(resume=decision)


def _notice(level: str, text: str) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex[:8], "level": level, "text": text, "at": time.time()}


@app.post("/api/sessions/{tid}/messages")
async def send_message(tid: str, body: SendMessage) -> dict[str, Any]:
    """提交用户消息：立即返回，进度走 GET /events 订阅。

    消息原文原样进对话，不剥改文本、不注入提示消息。文档路径直接写在消息里即可，
    由 Agent 自己读。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    graph = build_graph_with_providers()
    if _gate_pending(graph, tid):
        raise HTTPException(409, "当前有等待确认的门禁，请先在门禁卡片上完成选择，再继续对话")
    if _paused_midway(graph, tid):
        raise HTTPException(409, "流程已终止在半途：请先点输入框的「⏵ 继续」从断点续跑，再发送消息")
    result = await start_run(tid, {"messages": [HumanMessage(content=body.text)]})
    if not result.get("accepted"):
        raise HTTPException(409, result.get("reason", "该会话正在推进中"))
    return result


@app.post("/api/sessions/{tid}/stop")
async def stop_session(tid: str) -> dict[str, Any]:
    """用户终止当前推进：协作式，在下一个流事件边界生效，断点留在 checkpoint。

    只置停止标志立即返回，实际停止由 SSE 的 stopped 事件确认。门禁等待期
    没有 run 在跑，不接受终止（等价能力是门禁驳回）。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    bus = _bus(tid)
    if not _session_running(tid):
        raise HTTPException(409, "当前没有正在推进的流程")
    bus.stop_requested = True
    return {"accepted": True, "stopping": True}


@app.post("/api/sessions/{tid}/resume")
async def resume_session(tid: str) -> dict[str, Any]:
    """从断点继续推进（用户终止后的续跑）：stream(None) 恢复挂起节点。

    与服务重启自动续跑同机制；门禁挂起和未开始/已完成的会话不适用。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    graph = build_graph_with_providers()
    if _gate_pending(graph, tid):
        raise HTTPException(409, "当前有等待确认的门禁，请先在门禁卡片上完成选择，再继续推进")
    if not _paused_midway(graph, tid):
        raise HTTPException(409, "流程不在半途：已完成或尚未开始，无需继续")
    result = await start_run(tid, None)
    if not result.get("accepted"):
        raise HTTPException(409, result.get("reason", "该会话正在推进中"))
    return result


@app.post("/api/sessions/{tid}/gates")
async def decide_gate(tid: str, body: GateDecision) -> dict[str, Any]:
    """提交门禁决策：立即返回，进度走 GET /events 订阅。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    input_msg: Any = _gate_resume(
        body.decision, body.comment or "", ",".join(body.selected or []), body.fields,
        body.answers,
    )
    result = await start_run(tid, input_msg)
    if not result.get("accepted"):
        raise HTTPException(409, result.get("reason", "该会话正在推进中"))
    return result


class AdoptBody(BaseModel):
    case_ids: list[str] = []       # 测试卡上勾选采纳的用例（采纳 = 评审通过）


@app.post("/api/sessions/{tid}/review/adopt")
async def adopt_review(tid: str, body: AdoptBody) -> dict[str, Any]:
    """提交用例采纳 = 终审通过：仅当会话正停在 human_review 门禁时接受。

    组装 resume {"decision": "approve", "adopted": [...]}，review 节点把采纳
    集落 state.adopted_cases（沉淀建议卡预勾选与导出标记的数据源）。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    case_ids = [str(c).strip() for c in body.case_ids if str(c).strip()]
    if not case_ids:
        raise HTTPException(400, "至少勾选一条要采纳的用例")
    graph = build_graph_with_providers()
    snap = graph.get_state(_config(thread_id=tid))
    has_interrupt = any(getattr(t, "interrupts", None) for t in (snap.tasks or ()))
    if "review" not in list(snap.next or []) or not has_interrupt:
        raise HTTPException(409, "终审门禁尚未就绪：请等测试执行完成（门禁弹出）后再提交采纳")
    result = await start_run(tid, Command(resume={"decision": "approve", "adopted": case_ids}))
    if not result.get("accepted"):
        raise HTTPException(409, result.get("reason", "该会话正在推进中"))
    # 采纳即登记：完整结构化用例写入持久用例库（跨会话管理 / 独立沉淀的数据源）。
    # 登记失败不回滚采纳——用例库是衍生资产，仍可从原会话重新沉淀。
    registered = 0
    try:
        report = (snap.values or {}).get("test_report") or {}
        reg = register_adopted_cases(
            tid, [c for c in (report.get("test_cases") or []) if isinstance(c, dict)], case_ids
        )
        registered = reg.get("registered", 0)
    except Exception as e:  # pragma: no cover - 防御：库盘故障不影响采纳主流程
        print(f"[warn] case library register failed for {tid}: {e}")
    return {"accepted": True, "adopted": case_ids, "case_library_registered": registered}


@app.post("/api/sessions/{tid}/distill/dismiss")
def dismiss_distill_prompt(tid: str) -> dict[str, Any]:
    """沉淀建议卡「暂不」：落 checkpoint，会话恢复后不再提示。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    if _session_running(tid):
        raise HTTPException(409, "该会话正在推进中，请稍后再操作")
    graph = build_graph_with_providers()
    graph.update_state(_config(thread_id=tid), {"distill_dismissed": True})
    return {"dismissed": True}


# ═══════════════════════════════════════════════════════════════════
# 评审期人工补录用例：表单提交 / AI 规范化 / 删除
# ═══════════════════════════════════════════════════════════════════


class ManualCaseBody(BaseModel):
    """人工补录用例的表单字段（字段 = 用例设计规范的结构化约束）。"""

    tier: str = "functional"
    priority: str = "P1"
    case_type: str = "正向"
    title: str = ""
    target: str = ""
    precondition: str = ""
    steps: str = ""
    expected: str = ""
    data_requirement: str = ""
    rationale: str = ""
    normalize: bool = True     # 提交前 AI 规范化（默认开；失败自动降级原文入库）


class CaseNormalizeBody(BaseModel):
    """AI 规范化入参：自由描述（提取成用例）与/或已有字段（润色规范）。"""

    text: str = ""
    fields: ManualCaseBody | None = None


_CASE_KEYS = ("tier", "priority", "case_type", "title", "target", "precondition",
              "steps", "expected", "data_requirement", "rationale")

_NORM_SYSTEM = """你是测试用例设计规范助手。把给定的测试用例整理为规范用例，返回 JSON：
{"tier":"functional|performance|security","priority":"P0|P1|P2",
 "case_type":"正向|反向|边界值|等价类|状态流转|场景法|性能|安全",
 "title":"谁在什么条件下做什么、预期什么结果（一句话）",
 "target":"所属模块/功能点","precondition":"前置条件（账号/环境/数据状态）",
 "steps":"分步操作步骤，1. 2. 3. 编号祈使句","expected":"可验收的预期结果",
 "data_requirement":"测试数据要求（可空）","rationale":"设计依据（验收:<准则>/边界:<场景>/功能:<功能点>）"}
规则：保留用户原意，只做规范化与措辞补全，不新增场景、不删字段；用户未给的枚举字段按内容推断。"""


class _NormOut(BaseModel):
    tier: str = ""
    priority: str = ""
    case_type: str = ""
    title: str = ""
    target: str = ""
    precondition: str = ""
    steps: str = ""
    expected: str = ""
    data_requirement: str = ""
    rationale: str = ""


async def _normalize_case_fields(body: CaseNormalizeBody) -> tuple[dict[str, str], bool]:
    """AI 规范化：自由描述提取 / 字段润色。返回 (整理后字段, 是否成功)。

    mock 兜底或 LLM 失败都视为未规范化——mock 会编造数据，不能当作用户输入的
    整理结果；调用方降级用原文（人工补录永不因 AI 失败被阻塞）。
    """
    from devflow.llm_client import invoke_json

    parts = []
    if body.text.strip():
        parts.append(f"场景描述（据此提取用例）：\n{body.text.strip()}")
    if body.fields is not None:
        given = {k: str(getattr(body.fields, k) or "").strip() for k in _CASE_KEYS}
        parts.append("已有草稿字段（据此润色规范，保留原意）：\n" + json.dumps(
            {k: v for k, v in given.items() if v}, ensure_ascii=False))
    if not parts:
        raise HTTPException(400, "请提供场景描述或至少一个用例字段")
    meta: dict[str, Any] = {}
    out = await invoke_json(
        _NORM_SYSTEM, "\n\n".join(parts),
        response_model=_NormOut, response_type="case_normalize", meta=meta,
    )
    if meta.get("mock"):
        return {}, False
    cleaned = {k: str(out.get(k) or "").strip() for k in _CASE_KEYS}
    cleaned = {k: v for k, v in cleaned.items() if v}
    return cleaned, bool(cleaned)


def _manual_case_guard(graph: Any, tid: str) -> dict[str, Any]:
    """补录/删除的时机守卫：停在 review 门禁（interrupt 挂起）或流程已完成。

    与 adopt_review 同款 interrupt 检测；此时 update_state 只改黑板、不推进图。
    """
    snap = graph.get_state(_config(thread_id=tid))
    vals = snap.values or {}
    has_interrupt = any(getattr(t, "interrupts", None) for t in (snap.tasks or ()))
    at_review = "review" in list(snap.next or []) and has_interrupt
    if not at_review and vals.get("current_stage") != "done":
        raise HTTPException(409, "仅评审门禁待决或流程完成后可操作测试场景")
    return vals


def _rearm_review_interrupt(graph: Any, tid: str) -> None:
    """update_state 会吞掉挂起 interrupt 的标志位（next 仍停在 review，但
    tasks.interrupts 被清空）：让 review 节点重入一次，重新 interrupt 等待
    决策。节点只重算验收摘要（含新增用例数），无副作用。"""
    snap = graph.get_state(_config(thread_id=tid))
    has_interrupt = any(getattr(t, "interrupts", None) for t in (snap.tasks or ()))
    if "review" in list(snap.next or []) and not has_interrupt:
        list(graph.stream(None, _config(thread_id=tid), stream_mode="updates"))


def _apply_case_state(graph: Any, tid: str, patch: dict[str, Any]) -> None:
    """人工用例变更落库：update_state 写黑板 + 重入门禁（阻塞，调用方放线程池）。"""
    graph.update_state(_config(thread_id=tid), patch)
    _rearm_review_interrupt(graph, tid)


@app.post("/api/sessions/{tid}/cases/normalize")
async def normalize_manual_case(tid: str, body: CaseNormalizeBody) -> dict[str, Any]:
    """AI 规范化用例草稿（不落盘）：表单「从描述生成」与「润色」共用。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    fields, ok = await _normalize_case_fields(body)
    if not ok:
        return {"fields": body.fields.model_dump(exclude={"normalize"}) if body.fields else {},
                "normalized": False, "reason": "AI 规范化不可用（mock 兜底或调用失败），已保留原文"}
    return {"fields": fields, "normalized": True}


@app.post("/api/sessions/{tid}/cases")
async def add_manual_case(tid: str, body: ManualCaseBody) -> dict[str, Any]:
    """评审期人工补录用例：编号接续追加（TC-{max+1}）+ origin=manual + 镜像暂存。

    可选 AI 规范化（默认开，失败降级原文）；写 checkpoint（update_state，
    不推进图）并向总线推 test_report 产物事件（在线端原地重渲染测试卡）。
    """
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    for req_field in ("title", "steps", "expected"):
        if not str(getattr(body, req_field) or "").strip():
            raise HTTPException(400, f"必填字段缺失：{req_field}（标题/步骤/预期结果）")
    lock = _tid_lock(tid)
    if lock.locked():
        raise HTTPException(409, "该会话正在推进中，请稍后再操作")
    async with lock:
        graph = build_graph_with_providers()
        vals = _manual_case_guard(graph, tid)

        fields = {k: str(getattr(body, k) or "").strip() for k in _CASE_KEYS}
        normalized = False
        if body.normalize:
            try:
                improved, ok = await _normalize_case_fields(CaseNormalizeBody(fields=body))
                if ok:
                    fields.update(improved)
                    normalized = True
            except HTTPException:
                raise
            except Exception:  # noqa: BLE001 — AI 失败不阻塞补录，原文入库
                pass

        report = dict(vals.get("test_report") or {})
        cases = [dict(c) for c in (report.get("test_cases") or []) if isinstance(c, dict)]
        case = {**fields, "origin": "manual", "case_id": next_case_id(cases)}
        cases.append(case)
        report["test_cases"] = cases
        manual = [dict(c) for c in (vals.get("manual_cases") or []) if isinstance(c, dict)]
        manual.append(dict(case))
        await asyncio.to_thread(_apply_case_state, graph, tid,
                                {"test_report": report, "manual_cases": manual})
    _push_bus_event(tid, {"type": "artifact", "kind": "test_report", "payload": report})
    return {"accepted": True, "case": case, "normalized": normalized, "report": report}


@app.delete("/api/sessions/{tid}/cases/{case_id}")
async def delete_manual_case(tid: str, case_id: str) -> dict[str, Any]:
    """删除任意测试场景（AI 生成或人工补录均可）。其余编号不动（留空号保稳定）。"""
    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    lock = _tid_lock(tid)
    if lock.locked():
        raise HTTPException(409, "该会话正在推进中，请稍后再操作")
    async with lock:
        graph = build_graph_with_providers()
        vals = _manual_case_guard(graph, tid)
        report = dict(vals.get("test_report") or {})
        cases = [c for c in (report.get("test_cases") or []) if isinstance(c, dict)]
        target = next((c for c in cases if str(c.get("case_id") or "") == case_id), None)
        if target is None:
            raise HTTPException(404, f"用例不存在: {case_id}")
        report["test_cases"] = [c for c in cases if str(c.get("case_id") or "") != case_id]
        manual = [c for c in (vals.get("manual_cases") or [])
                  if isinstance(c, dict) and str(c.get("case_id") or "") != case_id]
        patch: dict[str, Any] = {"test_report": report, "manual_cases": manual}
        adopted = vals.get("adopted_cases")
        if isinstance(adopted, list):
            patch["adopted_cases"] = [x for x in adopted if str(x) != case_id]
        await asyncio.to_thread(_apply_case_state, graph, tid, patch)
    _push_bus_event(tid, {"type": "artifact", "kind": "test_report", "payload": report})
    return {"deleted": case_id, "report": report}


_TIER_NAME_TO_VAL = {"功能": "functional", "性能": "performance", "安全": "security"}


def _clean_imported_case_fields(imp: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k in _CASE_KEYS:
        if k in imp and imp[k] not in (None, ""):
            out[k] = str(imp[k]).strip()
    if "tier" in out:
        out["tier"] = _TIER_NAME_TO_VAL.get(out["tier"], out["tier"])
    if "priority" in out:
        out["priority"] = out["priority"].upper()
    return out


def _free_case_id(cases: list[dict[str, Any]], preferred: str = "") -> str:
    used = {str(c.get("case_id") or "") for c in cases if c.get("case_id")}
    cand = str(preferred or "").strip()
    if cand and cand not in used:
        return cand
    nid = next_case_id(cases)
    while nid in used:
        cases = [*cases, {"case_id": nid}]
        nid = next_case_id(cases)
    return nid


@app.post("/api/sessions/{tid}/cases/import")
async def import_session_cases(
    tid: str,
    file: UploadFile = File(...),
    replace: bool = Form(False),
) -> dict[str, Any]:
    """把编辑后的用例文件导回当前会话（.csv / .json；JSON 容忍用例数组 / test_report / 整份导出）。

    - 合并（默认）：按 case_id 更新已有（保留采纳状态），缺失/新编号追加为人工用例；
    - replace=True：用文件内容整体替换测试场景；文件外的旧用例被移除，采纳集取交集。
    必需字段（标题 / 步骤 / 预期）不全的行跳过并计数，不污染现有用例。
    """
    from devflow.case_markdown import cases_from_markdown
    from devflow.case_library import _cases_from_csv, _cases_from_json

    if not _thread_exists(tid):
        raise HTTPException(404, f"会话不存在: {tid}")
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".csv", ".json", ".md", ".markdown"):
        raise HTTPException(415, f"不支持的格式 {suffix}（仅 .csv / .json / .md）")
    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(413, "文件超过 5MB 上限")
    try:
        text = raw.decode("utf-8-sig")
        if suffix == ".csv":
            parsed = _cases_from_csv(text)
        elif suffix == ".json":
            parsed = _cases_from_json(json.loads(text))
        else:
            parsed = cases_from_markdown(text)
            if not parsed:
                # 自由格式 Markdown：AI 提取兜底（mock 兜底编造的数据不算解析结果）
                from devflow.case_extract import extract_cases

                try:
                    ai_cases, ok = await extract_cases(text)
                except Exception as e:  # noqa: BLE001 - 统一给出可读的 400
                    raise HTTPException(400, f"Markdown 未识别到用例结构，AI 解析也失败：{e}")
                if not ok or not ai_cases:
                    raise HTTPException(
                        400, "Markdown 未识别到用例结构（请按导出 CASES.md 格式编辑；AI 解析不可用/无结果）"
                    )
                parsed = ai_cases
    except HTTPException:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as e:
        raise HTTPException(400, f"解析失败：{e}")
    parsed = [c for c in (parsed or []) if isinstance(c, dict)]
    if not parsed:
        raise HTTPException(400, "未解析到任何测试场景（检查 CSV 表头 / JSON 结构 / CASES.md 格式）")
    lock = _tid_lock(tid)
    if lock.locked():
        raise HTTPException(409, "该会话正在推进中，请稍后再操作")
    async with lock:
        graph = build_graph_with_providers()
        vals = _manual_case_guard(graph, tid)
        report = dict(vals.get("test_report") or {})
        existing = [dict(c) for c in (report.get("test_cases") or []) if isinstance(c, dict)]
        old_adopted = vals.get("adopted_cases")
        adopted_list = [str(x) for x in old_adopted] if isinstance(old_adopted, list) else []
        existing_by_id = {
            str(c.get("case_id") or c.get("test_symbol") or ""): c for c in existing
        }
        added = updated = skipped = 0
        if replace:
            work: list[dict[str, Any]] = []
            used: set[str] = set()
            for imp in parsed:
                fields = _clean_imported_case_fields(imp)
                cid = str(imp.get("case_id") or "").strip()
                if cid and cid in existing_by_id and cid not in used:
                    base = existing_by_id[cid]
                    changed = any(str(base.get(k) or "") != str(v or "")
                                  for k, v in fields.items())
                    case = {**base, **fields, "case_id": cid,
                            "origin": "manual" if changed else (base.get("origin") or "manual")}
                    updated += 1
                else:
                    case = {"tier": "functional", "priority": "P1", "case_type": "正向",
                            **fields, "case_id": _free_case_id(work, cid if cid and cid not in used else ""),
                            "origin": "manual"}
                    added += 1
                if not all(str(case.get(k) or "").strip() for k in ("title", "steps", "expected")):
                    skipped += 1
                    continue
                used.add(str(case["case_id"]))
                work.append(case)
            if not work and parsed:
                raise HTTPException(400, "所有导入行都缺少必需字段（标题 / 步骤 / 预期），未改动当前用例")
            final_cases = work
            final_ids = {str(c.get("case_id") or "") for c in final_cases}
            new_adopted = [x for x in adopted_list if x in final_ids]
        else:
            work = existing
            index = {str(c.get("case_id") or c.get("test_symbol") or ""): i
                     for i, c in enumerate(work)}
            for imp in parsed:
                fields = _clean_imported_case_fields(imp)
                cid = str(imp.get("case_id") or "").strip()
                if cid and cid in index:
                    i = index[cid]
                    base = work[i]
                    changed = any(str(base.get(k) or "") != str(v or "")
                                  for k, v in fields.items())
                    merged = {**base, **fields, "case_id": cid,
                              "origin": "manual" if changed else base.get("origin")}
                    if all(str(merged.get(k) or "").strip() for k in ("title", "steps", "expected")):
                        work[i] = merged
                        updated += 1
                    else:
                        skipped += 1
                else:
                    case = {"tier": "functional", "priority": "P1", "case_type": "正向",
                            **fields, "case_id": _free_case_id(work, cid if cid else ""),
                            "origin": "manual"}
                    if all(str(case.get(k) or "").strip() for k in ("title", "steps", "expected")):
                        index[str(case["case_id"])] = len(work)
                        work.append(case)
                        added += 1
                    else:
                        skipped += 1
            final_cases = work
            new_adopted = adopted_list
        report["test_cases"] = final_cases
        final_ids = {str(c.get("case_id") or "") for c in final_cases}
        # 人工用例镜像：保留仍存在的人工/导入用例（供 AI 重出用例后重新追加）
        manual: list[dict[str, Any]] = []
        seen_manual: set[str] = set()
        for c in final_cases:
            if c.get("origin") != "manual":
                continue
            cid = str(c.get("case_id") or "")
            if cid and cid not in seen_manual:
                seen_manual.add(cid)
                manual.append(dict(c))
        patch: dict[str, Any] = {"test_report": report, "manual_cases": manual}
        if isinstance(old_adopted, list):
            patch["adopted_cases"] = new_adopted
        await asyncio.to_thread(_apply_case_state, graph, tid, patch)
    _push_bus_event(tid, {"type": "artifact", "kind": "test_report", "payload": report})
    return {
        "imported": len(final_cases),
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "replaced": bool(replace),
        "report": report,
        "adopted_cases": new_adopted if isinstance(old_adopted, list) else list(new_adopted),
    }


# ═══════════════════════════════════════════════════════════════════
# 服务重启：扫描进行中标记，对停在半途的会话自动续跑
# ═══════════════════════════════════════════════════════════════════


@app.on_event("startup")
async def resume_interrupted_runs() -> None:
    """重启续跑：上次进程内跑到一半的会话，从最后 checkpoint 自动推进到下一暂停点。

    只续跑停在「非门禁节点」的会话——门禁挂起说明在等用户决策，保持等待。
    """
    for warn in legacy_env_warnings():
        print(f"[migrate] {warn}", flush=True)
    await _startup_agent_check()
    d = _runs_dir()
    if not d.is_dir():
        return
    marks = list(d.glob("*.json"))
    if not marks:
        return
    print(f"[resume] 发现 {len(marks)} 个进行中标记，尝试自动续跑", flush=True)
    graph = build_graph_with_providers()
    for f in marks:
        tid = f.stem
        f.unlink(missing_ok=True)  # 标记先清掉；续跑真正启动时 start_run 会重打
        try:
            if not _thread_exists(tid):
                continue
            next_nodes = [str(n) for n in (graph.get_state(_config(thread_id=tid)).next or [])]
            if not next_nodes or set(next_nodes) & _GATE_NODES:
                print(f"[resume] {tid} 停在门禁/轮末（{next_nodes or 'END'}），保持等待用户", flush=True)
                continue
            result = await start_run(tid, None)
            print(f"[resume] {tid} 已自动续跑: accepted={result.get('accepted')}", flush=True)
        except Exception as e:  # noqa: BLE001 — 单会话续跑失败不影响其余
            print(f"[resume] {tid} 续跑失败: {e}", flush=True)


# ═══════════════════════════════════════════════════════════════════
# 静态资源
# ═══════════════════════════════════════════════════════════════════


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")



# ═══════════════════════════════════════════════════════════════════
# 首次启动预检（非阻塞）：缺 .env 时打印一次引导，不拦启动
# ═══════════════════════════════════════════════════════════════════

_note = first_run_notice()
if _note:
    print(_note, flush=True)


async def _startup_agent_check() -> None:
    """可选启动自检：必选 Agent 不可用则拒绝启动（DEVFLOW_STARTUP_AGENT_CHECK=1 开启）。

    默认关闭：探测要真起一次 ACP 握手，开发机/CI 里每次都跑太贵；需要时用
    `devflow doctor`、`POST /api/agents/check` 或这个开关。
    """
    if os.getenv("DEVFLOW_STARTUP_AGENT_CHECK", "0").strip().lower() in ("0", "false", "no", "off", ""):
        return
    reports = await asyncio.to_thread(agent_runtime.list_agents)
    # 占位实现（未接入的 Agent）不算「不可用」，不打扰启动日志
    bad = [
        r for r in reports
        if not r.get("ok") and (r.get("capabilities") or {}).get("implemented") is not False
    ]
    required = [r for r in bad if r.get("name") == settings.AGENT_NAME]
    if required:
        r = required[0]
        raise RuntimeError(
            f"Agent 自检失败，拒绝启动：{r['name']}（{r.get('detail')}）\n"
            "修复：安装 OpenCode 并执行 `opencode auth login`；"
            "或 DEVFLOW_AGENT=pi 并 `pi` 完成登录；"
            "或 DEVFLOW_STARTUP_AGENT_CHECK=0 关闭启动自检"
        )
    for r in bad:
        print(f"[agents] {r['name']} 不可用，相关阶段将失败：{r.get('detail')}", flush=True)


# Agent 选择 / 模型列表 / 轮内交互（权限请求与 Agent 提问）
from web.agent_api import interactions_router, router as agent_router  # noqa: E402

app.include_router(agent_router)
app.include_router(interactions_router)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
