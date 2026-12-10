"""agent_hub 会话 Provider：一条流程线程一条 Agent 会话，阶段只追加轮次。

与旧 opencode HTTP / `opencode run` 通道的区别只在于「传输」：
- 会话由 agent_hub 持有（ACP 或 Pi），跨阶段保留上下文；
- 权限模式由会话编译（plan / scope / build / auto），人可在轮内被问到；
- 产物仍按既有 envelope 契约解析，失败按 DevFlowError 上抛，不静默当成功。

测试设计复用 OpenCodeTestProvider 的 prompt 构建（技能契约 / feature / 清单注入），
只把「跑一次子进程」换成「在会话里追加一轮」。
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from typing import Any

from .. import agent_runtime
from ..config import settings
from ..errors import CliExitError, CliNotFoundError
from .base import (
    CodeChange,
    CodeEditProvider,
    CodeEditResult,
    CodeSearchHit,
    CodeSearchProvider,
    CodeSearchResult,
    QueryType,
    TestReport,
)
from .envelope import envelope_to_report
from .opencode import OpenCodeTestProvider, _extract_json_payload


def _json_hint(body: str) -> str:
    return (
        f"{body}\n\n"
        "输出要求：只输出一个 JSON 对象（不要 markdown 围栏、不要解释），"
        "字段名与上面约定完全一致；找不到内容就给空数组，不要编造文件路径。"
    )


def _with_decisions(session: dict[str, Any], prompt: str) -> str:
    """门禁决策作为用户轮次的一部分写回同一会话（一轮只发一次）。"""
    digest = str(session.get("decision_digest") or "")
    if not digest:
        return prompt
    session.pop("decision_digest", None)  # 只消费一次，避免每阶段重复灌
    return f"{digest}\n\n{prompt}"


class _SessionMixin:
    stage = "search"
    last_session: dict[str, Any] | None = None

    def _prepare(self, project_root: str, session_id: str | None) -> dict[str, Any]:
        state = agent_runtime.state_for(session_id)
        session = agent_runtime.ensure_session(
            state,
            stage=self.stage,
            project_root=project_root,
        )
        return {"agent_session": session}

    async def _run(self, project_root: str, session_id: str | None, prompt: str) -> tuple[str, str | None]:
        state = self._prepare(project_root, session_id)
        prompt = _with_decisions(state["agent_session"], prompt)
        text, session = await asyncio.to_thread(
            agent_runtime.turn,
            state,
            prompt,
            stage=self.stage,
            timeout=float(settings.AGENT_TURN_TIMEOUT_SEC),
        )
        # 本轮是否真的问过人：Agent 默认可能不请求权限，不能假装已获确认
        self.last_session = session
        return text, session.get("session_id")


class AgentHubSearchProvider(_SessionMixin, CodeSearchProvider):
    """阶段二：会话内语义检索，返回结构化命中。"""

    name = "agent_search"
    stage = "search"

    async def search(
        self,
        project_root: str,
        query_text: str,
        *,
        query_type: QueryType = "semantic",
        target_symbols: list[str] | None = None,
        scope_files: list[str] | None = None,
        max_results: int = 20,
        session_id: str | None = None,
    ) -> CodeSearchResult:
        prompt = _json_hint(
            "在本项目里做一次代码检索，供后续改码使用。\n"
            f"检索意图：{query_text}\n"
            f"检索方式：{query_type}\n"
            f"目标符号：{target_symbols or '（未限定）'}\n"
            f"限定文件：{scope_files or '（全项目）'}\n"
            f"最多返回 {max_results} 条。\n\n"
            "只输出 JSON：\n"
            '{"results": [{"file_path": "相对路径", "symbol_name": "符号或null",'
            ' "line_start": 1, "line_end": 10, "code_snippet": "关键代码",'
            ' "relevance_score": 0.0, "callers": [], "callees": []}]}'
        )
        text, sid = await self._run(project_root, session_id, prompt)
        payload = _extract_json_payload(text)
        if not isinstance(payload, dict):
            raise CliExitError(
                f"会话检索 JSON 解析失败: {text[:200]}", stderr_tail=text[-200:]
            )
        results: list[CodeSearchHit] = []
        for r in payload.get("results") or []:
            if not isinstance(r, dict):
                continue
            results.append(
                {
                    "file_path": r.get("file_path", ""),
                    "symbol_name": r.get("symbol_name"),
                    "line_start": int(r.get("line_start", 1) or 1),
                    "line_end": int(r.get("line_end", 1) or 1),
                    "code_snippet": r.get("code_snippet", ""),
                    "relevance_score": float(r.get("relevance_score", 0.0) or 0),
                    "callers": list(r.get("callers") or []),
                    "callees": list(r.get("callees") or []),
                }
            )
        return {
            "session_id": sid or session_id,
            "total": len(results),
            "results": results,
            "raw": payload,
        }


class AgentHubEditProvider(_SessionMixin, CodeEditProvider):
    """阶段三：会话内改码，Agent 就地写文件，返回变更清单。

    落盘走 in_place（文件已是目标状态），diff 仅作门禁展示：项目是 git 仓库时
    取 `git diff`，否则留空——apply_code 对 in_place 变更不依赖 diff 上下文。
    """

    name = "agent_edit"
    stage = "code"

    async def generate(
        self,
        project_root: str,
        instruction: str,
        *,
        logic_graph_node_id: str | None = None,
        related_files: list[dict[str, Any]] | None = None,
        acceptance: list[str] | None = None,
        run_lint: bool = True,
        session_id: str | None = None,
    ) -> CodeEditResult:
        if not Path(project_root).is_dir():
            raise CliNotFoundError(f"项目目录不存在: {project_root!r}")

        context = ""
        if related_files:
            blocks = []
            for f in related_files[:10]:
                blocks.append(
                    f"- {f.get('file_path')}\n```\n{str(f.get('code_snippet') or '')[:1500]}\n```"
                )
            context = "\n\n参考代码（只读上下文，按需自行核实）：\n" + "\n".join(blocks)

        prompt = _json_hint(
            "在本项目里按下面的修改要求直接改代码（你自己动手改文件，不要只给建议）。\n"
            f"### 修改要求\n{instruction}\n"
            + ("\n### 验收标准\n" + "\n".join(f"- {a}" for a in acceptance) if acceptance else "")
            + context
            + "\n\n改完后只输出 JSON 清单（不要贴大段代码）：\n"
            '{"changes": [{"file_path": "相对路径", "action": "create|update|delete"}],'
            ' "lint": {"passed": true, "issues": []}}'
        )
        text, sid = await self._run(project_root, session_id, prompt)
        payload = _extract_json_payload(text)
        if not isinstance(payload, dict):
            raise CliExitError(
                f"会话改码 JSON 解析失败: {text[:200]}", stderr_tail=text[-200:]
            )
        changes: list[CodeChange] = []
        for c in payload.get("changes") or []:
            if not isinstance(c, dict) or not c.get("file_path"):
                continue
            rel = str(c["file_path"])
            path = Path(project_root) / rel
            action = str(c.get("action") or "update")
            if action not in ("create", "created", "update", "delete"):
                action = "update"
            if action in ("create", "created"):
                action = "create"
            content: str | None = None
            if action != "delete" and path.is_file():
                try:
                    content = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    content = None
            changes.append(
                {
                    "file_path": rel,
                    "action": action,  # type: ignore[typeddict-item]
                    "diff_unified": _git_diff(project_root, rel),
                    "content_after": content,
                    "in_place": True,
                }
            )
        lint_raw = payload.get("lint") or {}
        notes = []
        if changes and not any(c["diff_unified"] for c in changes) and not _is_git_repo(project_root):
            notes.append("非 git 项目：无 diff 可展示，按 content_after 整文件审查（apply_code 走 in_place）")
        if not _had_user_confirmation(self.last_session):
            notes.append("本轮改码未触发人工确认（Agent 未请求权限），审查点：apply_code 的 diff 门禁")
        return {
            "session_id": sid or session_id,
            "changes": changes,
            "lint": list(lint_raw.get("issues") or []),
            "lint_passed": bool(lint_raw.get("passed", True)),
            "notes": notes,
        }


class AgentHubTestProvider(OpenCodeTestProvider):
    """阶段三：会话内测试设计；prompt 构建沿用 opencode 实现，只换传输。"""

    name = "agent_test"

    def __init__(self) -> None:
        # 只需要 prompt 构建 + 产物归一；CLI/HTTP 配置仅用于父类内部字段占位
        self.bin_path = settings.AGENT_NAME
        self.agent = settings.OPENCODE_AGENT
        self.model = settings.AGENT_MODEL
        self.timeout_sec = settings.AGENT_TURN_TIMEOUT_SEC
        self.extra_args = []

    async def _run_opencode(
        self,
        project_root: str,
        prompt: str,
        *,
        session_id: str | None = None,
        env_extra: dict[str, str] | None = None,
    ) -> str:
        del env_extra  # 权限由会话模式决定，不再靠子进程环境变量
        state = agent_runtime.state_for(session_id)
        session = agent_runtime.ensure_session(state, stage="test", project_root=project_root)
        text, _ = await asyncio.to_thread(
            agent_runtime.turn,
            {"agent_session": session},
            _with_decisions(session, prompt),
            stage="test",
            timeout=float(settings.AGENT_TURN_TIMEOUT_SEC),
        )
        return text

    def _envelope_to_report(
        self,
        payload: dict[str, Any],
        *,
        feature: dict[str, Any] | None,
        target_symbols: list[str],
        session_id: str | None,
    ) -> TestReport:
        return envelope_to_report(
            payload,
            feature=feature,
            target_symbols=target_symbols,
            session_id=session_id,
            source="agent session",
        )


def _had_user_confirmation(session: dict[str, Any] | None) -> bool:
    """本轮是否出现过人工裁决（权限请求被用户答复）。"""
    for item in (session or {}).get("last_interactions") or []:
        if item.get("source") == "user":
            return True
    return False


def _is_git_repo(project_root: str) -> bool:
    return (Path(project_root) / ".git").exists()


def _git_diff(project_root: str, rel_path: str) -> str:
    """有 git 仓库就取工作区 diff（门禁展示用）；失败返回空串。"""
    try:
        proc = subprocess.run(
            ["git", "diff", "-U3", "--", rel_path],
            cwd=project_root,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""
