"""需求/会话的环境 + 代码仓库绑定解析与 Agent handoff 文本。

会话绑定 = 一个部署环境文档 + 0..N 个代码仓库（每仓 source local/git + 显式 branch）。
状态字段：environment_id / environment_doc / code_repos（解析后的绑定列表）。
"""
from __future__ import annotations

from typing import Any

from .code_repos import get_repo, materialize_repo_source
from .config import settings
from .environments import get_environment


def resolve_binding(
    *,
    environment_id: str = "",
    code_repos: list[dict[str, Any]] | None = None,
    project_root: str = "",
) -> dict[str, Any]:
    env_id = str(environment_id or "").strip()
    env_doc = ""
    if env_id:
        rec = get_environment(env_id, project_root)
        if rec is None:
            raise ValueError(f"环境不存在: {env_id}")
        env_doc = rec["raw"]
    resolved: list[dict[str, Any]] = []
    for raw in code_repos or []:
        if not isinstance(raw, dict):
            continue
        rid = str(raw.get("repo_id") or "").strip()
        if not rid:
            continue
        repo = get_repo(rid, project_root)
        if repo is None:
            raise ValueError(f"代码仓库不存在: {rid}")
        resolved.append(materialize_repo_source(
            repo,
            source=str(raw.get("source") or "local"),
            branch=str(raw.get("branch") or ""),
        ))
    return {
        "environment_id": env_id,
        "environment_doc": env_doc,
        "code_repos": resolved,
    }


def build_binding_patch(result: dict[str, Any], req: dict[str, Any] | None = None) -> dict[str, Any]:
    """绑定结果 → state patch；有可用仓库时把第一个仓库根设为 requirement.project_root。

    旧会话/未选仓库时不动 requirement，保留原有代码根/仅需求模式语义。
    """
    patch: dict[str, Any] = {
        "environment_id": result.get("environment_id", ""),
        "environment_doc": result.get("environment_doc", ""),
        "code_repos": list(result.get("code_repos") or []),
    }
    primary = next(
        (r for r in patch["code_repos"] if r.get("root") and not r.get("error")),
        None,
    )
    if primary is not None:
        new_req = dict(req or {})
        new_req["project_root"] = primary["root"]
        new_req["existing_code_accessible"] = True
        patch["requirement"] = new_req
    return patch


def environment_handoff(state: dict[str, Any], *, limit: int | None = None) -> str:
    """把所选环境文档（主索引）+ 代码仓库绑定压成交付给 Agent 的上下文块。"""
    doc = str((state or {}).get("environment_doc") or "").strip()
    repos = [r for r in ((state or {}).get("code_repos") or []) if isinstance(r, dict)]
    if not doc and not repos:
        return ""
    budget = int(limit or getattr(settings, "HANDOFF_MAX_CHARS", 8000) or 8000)
    parts: list[str] = []
    if doc:
        if len(doc) > budget:
            doc = doc[:budget].rstrip() + "\n…（已截断）"
        parts.append(
            "### 部署环境文档（环境主索引：连接方式 / 应用与进程启动 / 业务启动指引）\n" + doc
        )
    if repos:
        lines = ["### 已启用代码仓库（按环境文档里的应用/进程指引定位对应仓库与代码入口）"]
        for r in repos:
            desc = (
                f"- {r.get('repo_id')}（{r.get('name')}）：来源 {r.get('source')} · "
                f"分支 {r.get('branch') or '（无）'}"
            )
            if r.get("root"):
                desc += f" · 路径 `{r.get('root')}`"
            desc += " · " + ("只读分析副本" if r.get("readonly") else "本地可改")
            if r.get("apps"):
                desc += " · 应用 " + "、".join(str(x) for x in r["apps"])
            if r.get("error"):
                desc += f" · ⚠ {r.get('error')}"
            lines.append(desc)
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


__all__ = ["build_binding_patch", "environment_handoff", "resolve_binding"]
