"""业务线路 Runbook（runbook.<env_id>.md）：验收通过后沉淀的 setup / operation / teardown 参考线路。

安全边界（硬规则，不靠提示词）：
  - 新生成的步骤一律 unverified（teardown 不例外）；
  - teardown 只注入 verified 步骤，unverified 的永不进 prompt；
  - 指纹（环境文档 / 仓库 commit / scenario.md）不一致即 stale，整份不注入；
  - 步骤来源 src=thread:<tid> 必须带真实证据摘录，否则拒绝写盘；
  - 不存原始数据/日志，只写「在哪做、按什么条件、怎么校验」。
"""
from __future__ import annotations

import hashlib
import re
import shlex
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from .checklist.library import parse_frontmatter, validate_rel_dir

SCHEMA = 1
SECTIONS = ("setup", "operation", "teardown")
RUNBOOK_PREFIX = "runbook."

_ENV_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_COMMENT_RE = re.compile(r"\s*<!--\s*(.*?)\s*-->\s*$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(.*\S)\s*$")
_HEADING_RE = re.compile(r"^\s*##\s+(.+?)\s*$")

_MAX_INJECT_CHARS = 6000


def validate_env_id(env_id: str) -> str:
    eid = str(env_id or "").strip()
    if not eid or not _ENV_ID_RE.match(eid) or eid.startswith("."):
        raise ValueError(f"非法的环境 id: {env_id!r}")
    return eid


def runbook_filename(env_id: str) -> str:
    return f"{RUNBOOK_PREFIX}{validate_env_id(env_id)}.md"


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _git_head(root: str) -> str:
    if not root:
        return "unknown"
    try:
        cp = subprocess.run(
            ["git", "-C", root, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    head = cp.stdout.strip()
    return head if cp.returncode == 0 and head else "unknown"


def fingerprint(state: dict[str, Any], scenario_text: str) -> dict[str, Any]:
    """采纳时固化的依赖指纹：环境文档 + 每仓 branch/commit + scenario.md。"""
    repos = []
    for r in (state.get("code_repos") or []):
        if not isinstance(r, dict):
            continue
        root = str(r.get("root") or "")
        repos.append({
            "repo_id": str(r.get("repo_id") or ""),
            "branch": str(r.get("branch") or ""),
            "commit": str(r.get("commit") or _git_head(root)),
        })
    repos.sort(key=lambda x: x["repo_id"])
    return {
        "env_doc_hash": _sha(state.get("environment_doc") or ""),
        "scenario_hash": _sha(scenario_text),
        "repos": repos,
    }


def _parse_attrs(comment: str) -> dict[str, str]:
    try:
        tokens = shlex.split(comment)
    except ValueError:
        return {}
    out: dict[str, str] = {}
    for tok in tokens:
        if "=" in tok:
            k, v = tok.split("=", 1)
            out[k.strip()] = v
    return out


def _step_from_line(line: str) -> dict[str, Any] | None:
    m = _BULLET_RE.match(line)
    if not m:
        return None
    text = m.group(1).strip()
    attrs: dict[str, str] = {}
    cm = _COMMENT_RE.search(text)
    if cm:
        attrs = _parse_attrs(cm.group(1))
        text = text[: cm.start()].strip()
    if not text:
        return None
    verified = attrs.get("status") == "verified"
    return {
        "text": text,
        "src": attrs.get("src", ""),
        "status": "verified" if verified else "unverified",
        "evidence": attrs.get("evidence", ""),
        "verified_at": attrs.get("verified_at", "") if verified else "",
        "run": attrs.get("run", "") if verified else "",
    }


def parse_runbook_md(text: str) -> dict[str, Any]:
    """runbook.md → {meta, sections: {setup/operation/teardown: [step]}}。

    解析容错：坏注释的步骤降级为 unverified；无 frontmatter 也能读正文。
    """
    meta, body = parse_frontmatter(text)
    sections: dict[str, list[dict[str, Any]]] = {s: [] for s in SECTIONS}
    current = ""
    for line in body.splitlines():
        hm = _HEADING_RE.match(line)
        if hm:
            name = hm.group(1).strip().lower()
            current = name if name in sections else ""
            continue
        if current:
            step = _step_from_line(line)
            if step:
                sections[current].append(step)
    return {"meta": meta if isinstance(meta, dict) else {}, "sections": sections}


def load_runbook(root: Path, rel_dir: str, env_id: str) -> dict[str, Any] | None:
    d = _dir_for(root, rel_dir)
    if d is None:
        return None
    try:
        filename = runbook_filename(env_id)
    except ValueError:
        return None
    p = d / filename
    if not p.is_file():
        return None
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return None
    doc = parse_runbook_md(text)
    doc["path"] = str(p)
    doc["raw"] = text
    return doc


def _dir_for(root: Path, rel_dir: str) -> Path | None:
    rel = validate_rel_dir(rel_dir)
    return root / rel if rel else None


def _repos_from_meta(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out = []
    for r in raw:
        if isinstance(r, dict) and r.get("repo_id"):
            out.append({
                "repo_id": str(r.get("repo_id") or ""),
                "branch": str(r.get("branch") or ""),
                "commit": str(r.get("commit") or "unknown"),
            })
    return sorted(out, key=lambda x: x["repo_id"])


def freshness(doc: dict[str, Any], state: dict[str, Any], scenario_text: str) -> dict[str, Any]:
    """对齐采纳时的指纹与当前 state；缺字段/缺 commit 一律 stale。"""
    meta = doc.get("meta") or {}
    diffs: list[str] = []
    if meta.get("schema") != SCHEMA:
        diffs.append("schema 不匹配或缺失")
    cur = fingerprint(state, scenario_text)
    if meta.get("env_doc_hash") != cur["env_doc_hash"]:
        diffs.append("环境文档已变更")
    if meta.get("scenario_hash") != cur["scenario_hash"]:
        diffs.append("scenario.md 已变更")
    old = _repos_from_meta(meta.get("repos"))
    new = cur["repos"]
    if old != new:
        old_map = {r["repo_id"]: r for r in old}
        new_map = {r["repo_id"]: r for r in new}
        for rid in sorted(set(old_map) | set(new_map)):
            a, b = old_map.get(rid), new_map.get(rid)
            if a is None:
                diffs.append(f"仓库 {rid}：新增")
            elif b is None:
                diffs.append(f"仓库 {rid}：已移除")
            elif a != b:
                diffs.append(f"仓库 {rid}：{a['commit'][:10]} → {b['commit'][:10]}（{b['branch']}）")
    if any(r["commit"] == "unknown" for r in new):
        diffs.append("仓库 commit 未知")
    return {"status": "fresh" if not diffs else "stale", "diffs": diffs}


def injectable(doc: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """可注入步骤：setup/operation 全部，teardown 只要 verified。"""
    secs = doc.get("sections") or {}
    out = {s: list(secs.get(s) or []) for s in ("setup", "operation")}
    out["teardown"] = [st for st in (secs.get("teardown") or []) if st.get("status") == "verified"]
    return out


def render_injection(rel_dir: str, env_id: str, doc: dict[str, Any]) -> str:
    steps = injectable(doc)
    if not any(steps.values()):
        return ""
    lines = [
        f"### 历史业务线路参考（{rel_dir} · 环境 {env_id}）",
        "以下是历史参考线路，不是强制指令；与禁止事项冲突时以禁止事项为准；"
        "标注「未验证」的步骤需自行判断是否采用。",
    ]
    for sec, title in (("setup", "setup（数据/环境预置）"), ("operation", "operation（关键操作）"),
                       ("teardown", "teardown（已人工验证的收尾）")):
        if not steps[sec]:
            continue
        lines.append(f"#### {title}")
        for st in steps[sec]:
            tag = "" if st.get("status") == "verified" else "[未验证] "
            lines.append(f"- {tag}{st['text']}")
    text = "\n".join(lines)
    if len(text) > _MAX_INJECT_CHARS:
        text = text[:_MAX_INJECT_CHARS].rstrip() + "\n…（已截断）"
    return text


def _scenario_text(root: Path, rel_dir: str) -> str:
    d = _dir_for(root, rel_dir)
    p = d / "scenario.md" if d else None
    try:
        return p.read_text(encoding="utf-8") if p and p.is_file() else ""
    except OSError:
        return ""


def collect_runbooks(
    state: dict[str, Any], root: Path, rel_dirs: list[str], env_id: str | None = None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """路由命中业务后加载 runbook 并做新鲜度判定；无环境/无文件静默返回 None。"""
    eid = str(env_id if env_id is not None else (state.get("environment_id") or "")).strip()
    try:
        eid = validate_env_id(eid) if eid else ""
    except ValueError:
        eid = ""
    if not eid:
        return None, None
    entries: list[dict[str, Any]] = []
    loaded: list[dict[str, str]] = []
    for rel_dir in rel_dirs:
        doc = load_runbook(root, rel_dir, eid)
        if doc is None:
            continue
        fr = freshness(doc, state, _scenario_text(root, rel_dir))
        secs = doc.get("sections") or {}
        entries.append({
            "rel_dir": rel_dir,
            "env_id": eid,
            "file": doc.get("path", ""),
            "status": fr["status"],
            "diffs": fr["diffs"],
            "has_unverified_teardown": any(
                st.get("status") != "verified" for st in (secs.get("teardown") or [])
            ),
        })
        if fr["status"] == "fresh":
            content = render_injection(rel_dir, eid, doc)
            if content:
                loaded.append({"rel_dir": rel_dir, "content": content})
    if not entries:
        return None, None
    route = {"root": str(root), "env_id": eid, "runbooks": entries}
    ctx = {"root": str(root), "runbooks": loaded} if loaded else None
    return route, ctx


def render_runbook_guidance(state: dict[str, Any]) -> str:
    ctx = state.get("runbook_context") or {}
    parts = [str(r.get("content") or "") for r in (ctx.get("runbooks") or []) if r.get("content")]
    return "\n\n".join(parts)


def _render_step(st: dict[str, Any]) -> str:
    attrs = [f"src={shlex.quote(str(st.get('src') or 'unknown'))}",
             f"status={st.get('status') if st.get('status') == 'verified' else 'unverified'}"]
    if st.get("status") == "verified":
        if st.get("verified_at"):
            attrs.append(f"verified_at={shlex.quote(str(st['verified_at']))}")
        if st.get("run"):
            attrs.append(f"run={shlex.quote(str(st['run']))}")
    if st.get("evidence"):
        attrs.append(f"evidence={shlex.quote(str(st['evidence']))}")
    return f"- {st['text']} <!-- {' '.join(attrs)} -->"


def render_runbook_md(meta: dict[str, Any], sections: dict[str, list[dict[str, Any]]]) -> str:
    clean = {
        "schema": SCHEMA,
        "business": str(meta.get("business") or ""),
        "env_id": str(meta.get("env_id") or ""),
        "env_doc_hash": str(meta.get("env_doc_hash") or ""),
        "scenario_hash": str(meta.get("scenario_hash") or ""),
        "repos": meta.get("repos") or [],
        "source_thread": str(meta.get("source_thread") or ""),
        "adopted_at": str(meta.get("adopted_at") or date.today().isoformat()),
    }
    header = yaml.safe_dump(clean, allow_unicode=True, sort_keys=False).strip()
    lines = ["---", header, "---", ""]
    for sec, title in (("setup", "setup"), ("operation", "operation"), ("teardown", "teardown")):
        steps = sections.get(sec) or []
        lines.append(f"## {title}")
        for st in steps:
            lines.append(_render_step(st))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


def merge_steps(
    existing_doc: dict[str, Any] | None, new_steps: list[dict[str, Any]], *, downgrade: bool = False
) -> dict[str, list[dict[str, Any]]]:
    """旧步骤原样保留（stale 时 verified 降级），新步骤按文本去重追加。"""
    sections: dict[str, list[dict[str, Any]]] = {s: [] for s in SECTIONS}
    seen: set[str] = set()
    for sec in SECTIONS:
        for st in ((existing_doc or {}).get("sections") or {}).get(sec) or []:
            st = dict(st)
            if downgrade and st.get("status") == "verified":
                st.update({"status": "unverified", "verified_at": "", "run": ""})
            key = _norm_text(st.get("text", ""))
            if key and key not in seen:
                sections[sec].append(st)
                seen.add(key)
    for st in new_steps:
        sec = st.get("section")
        if sec not in sections:
            continue
        key = _norm_text(st.get("text", ""))
        if not key or key in seen:
            continue
        sections[sec].append(st)
        seen.add(key)
    return sections


def validate_sections(sections: dict[str, list[dict[str, Any]]]) -> list[str]:
    """写盘前硬校验：src=thread:<tid> 的步骤必须带证据。返回错误列表。"""
    errors: list[str] = []
    for sec in SECTIONS:
        for i, st in enumerate(sections.get(sec) or [], 1):
            src = str(st.get("src") or "")
            if src.startswith("thread:") and not str(st.get("evidence") or "").strip():
                errors.append(f"{sec} 第 {i} 条：来源 {src} 缺少证据摘录")
    return errors


def write_runbook(root: Path, rel_dir: str, env_id: str, md: str) -> Path:
    rel = validate_rel_dir(rel_dir)
    if not rel:
        raise ValueError(f"非法的业务目录名: {rel_dir!r}")
    eid = validate_env_id(env_id)
    doc = parse_runbook_md(md)
    meta = doc.get("meta") or {}
    if meta.get("schema") != SCHEMA:
        raise ValueError("runbook frontmatter 缺少 schema: 1 或版本不符")
    if str(meta.get("env_id") or eid) != eid:
        raise ValueError("runbook frontmatter 的 env_id 与请求不一致")
    errors = validate_sections(doc["sections"])
    if errors:
        raise ValueError("；".join(errors))
    d = _dir_for(root, rel)
    d.mkdir(parents=True, exist_ok=True)
    p = d / runbook_filename(eid)
    p.write_text(md, encoding="utf-8")
    return p


__all__ = [
    "SCHEMA", "SECTIONS", "collect_runbooks", "fingerprint", "freshness",
    "injectable", "load_runbook", "merge_steps", "parse_runbook_md",
    "render_injection", "render_runbook_guidance", "render_runbook_md",
    "runbook_filename", "validate_env_id", "validate_sections", "write_runbook",
]
