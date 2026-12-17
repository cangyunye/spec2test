"""需求记事本：业务线 → 时间线 → 需求条目（可选拷问对话与方案）。

文件化存储（与 environments / checklist 一致，人可改）：
  data/notebooks/<line_id>/
    line.md                 业务线：frontmatter name/description + 正文背景（可自然语言）
    <entry_id>.md           需求条目：frontmatter title/created_at/updated_at/change_type/sessions + 正文原始笔记
    <entry_id>.plan.md      可选方案（固定六段结构，由拷问对话生成或手写）
    <entry_id>.chat.jsonl   拷问对话记录（每行一条 {role, content, at}）

时间线 = 业务线下条目按 created_at 倒序。澄清（拷问对话 + 方案）是可选的
纯需求设计环节，不阻止条目被直接选入新会话（有方案注入方案，否则注入原始笔记）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .checklist.library import parse_frontmatter
from .config import settings

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
LINE_FILE = "line.md"
PLAN_SUFFIX = ".plan.md"
CHAT_SUFFIX = ".chat.jsonl"
CHANGE_TYPES = ("new", "change", "fix", "decision")
PLAN_SECTIONS = ("背景与目标", "范围与非目标", "需求变更", "验收标准", "约束与风险", "实施任务")
_PLACEHOLDER_RE = re.compile(r"(TODO|TBD|待定|待补充|待确认|\?\?\?)", re.I)
_HEADING_RE = re.compile(r"^\s*##\s+(.+?)\s*$")
_NUM_PREFIX_RE = re.compile(r"^\s*\d+[.、)\s]*")
_LINK_RE = re.compile(r"\[([^\]]*)\]\(notebook:([^)\s]+)\)")
_LINK_HINT = "引用其他需求条目时写成 [标题](notebook:<业务线>/<条目id>)，且只能引用条目索引里已有的条目。"

CHAT_SYSTEM_PROMPT = """你是需求澄清助手，目标是把用户的需求笔记通过对话拷问、具体化为清晰可执行的方案。
遵循 OpenSpec / Superpowers 式需求澄清约束：
- 一次只追问一个当前最关键的信息缺口，并附上你的推荐答案（用户回复「同意」即采纳）。
- 覆盖六个方面：背景与目标、范围与非目标、需求变更、验收标准（可独立验证）、约束与风险、实施任务。
- 只基于用户提供或确认的事实，不编造；用户笔记已清晰时直接指出已足够，并提示可点「生成方案」。
- 回复简洁，使用与用户相同的语言。
- """ + _LINK_HINT

PLAN_SYSTEM_PROMPT = """你是需求方案整理专家。基于用户的需求笔记与澄清对话，输出一份清晰的需求方案 Markdown。
必须严格使用以下六个二级标题，不可遗漏、改名、留空：
## 背景与目标
## 范围与非目标
## 需求变更
## 验收标准
## 约束与风险
## 实施任务
只输出方案 Markdown 本身，不要代码块围栏、不要额外前言后语；信息缺失处明确写「待确认：…」，不要编造。
""" + _LINK_HINT


# ═══════════════════════════════════════════════════════════════════
# 路径与校验
# ═══════════════════════════════════════════════════════════════════

def resolve_root(project_root: str = "") -> Path:
    env_root = os.getenv("DEVFLOW_NOTEBOOKS_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser()
    if project_root:
        cand = Path(project_root).expanduser() / ".notebooks"
        if cand.is_dir():
            return cand
    return settings.CHECKPOINT_SQLITE_PATH.parent / "notebooks"


def validate_line_id(line_id: str) -> str:
    lid = str(line_id or "").strip()
    if not lid or not _ID_RE.match(lid) or lid.startswith("."):
        raise ValueError(f"业务线 id 非法: {line_id!r}（仅限字母数字开头、含字母数字 _ . -）")
    return lid


def validate_entry_id(entry_id: str) -> str:
    eid = str(entry_id or "").strip()
    if not eid or not _ID_RE.match(eid) or eid.startswith("."):
        raise ValueError(f"条目 id 非法: {entry_id!r}")
    return eid


def parse_ref(ref: str) -> tuple[str, str]:
    raw = str(ref or "").strip()
    parts = raw.split("/")
    if len(parts) != 2:
        raise ValueError(f"记事本引用格式应为 <业务线>/<条目>: {ref!r}")
    return validate_line_id(parts[0]), validate_entry_id(parts[1])


def _line_dir(root: Path, line_id: str) -> Path:
    return root / validate_line_id(line_id)


def _entry_paths(line_dir: Path, entry_id: str) -> tuple[Path, Path, Path]:
    eid = validate_entry_id(entry_id)
    return (
        line_dir / f"{eid}.md",
        line_dir / f"{eid}{PLAN_SUFFIX}",
        line_dir / f"{eid}{CHAT_SUFFIX}",
    )


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _write_frontmatter(path: Path, meta: dict[str, Any], body: str = "") -> None:
    header = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    text = str(body or "").strip()
    path.write_text(f"---\n{header}\n---\n\n{text}\n" if text else f"---\n{header}\n---\n", encoding="utf-8")


def _normalize_change_type(value: Any) -> str:
    v = str(value or "").strip().lower()
    return v if v in CHANGE_TYPES else "new"


# ═══════════════════════════════════════════════════════════════════
# 业务线
# ═══════════════════════════════════════════════════════════════════

def _read_line(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    meta, body = parse_frontmatter(raw)
    line_id = path.parent.name
    return {
        "id": line_id,
        "name": str(meta.get("name") or line_id).strip(),
        "description": str(meta.get("description") or "").strip(),
        "body": body,
        "raw": raw,
        "path": str(path),
    }


def _read_entry(line_dir: Path, entry_id: str, *, with_body: bool = True) -> dict[str, Any]:
    md_path, plan_path, chat_path = _entry_paths(line_dir, entry_id)
    if not md_path.is_file():
        raise FileNotFoundError(f"需求条目不存在: {entry_id}")
    raw = md_path.read_text(encoding="utf-8", errors="replace")
    meta, body = parse_frontmatter(raw)
    sessions = []
    for s in meta.get("sessions") or []:
        if isinstance(s, dict) and str(s.get("thread_id") or "").strip():
            sessions.append({
                "thread_id": str(s["thread_id"]).strip(),
                "created_at": str(s.get("created_at") or ""),
            })
    plan = ""
    if plan_path.is_file():
        try:
            plan = plan_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            plan = ""
    note = body if with_body else ""
    rec: dict[str, Any] = {
        "id": entry_id,
        "line_id": line_dir.name,
        "title": str(meta.get("title") or "").strip() or entry_id,
        "created_at": str(meta.get("created_at") or ""),
        "updated_at": str(meta.get("updated_at") or meta.get("created_at") or ""),
        "change_type": _normalize_change_type(meta.get("change_type")),
        "sessions": sessions,
        "has_note": bool(body.strip()),
        "has_plan": bool(plan),
    }
    if with_body:
        rec["note"] = note
        rec["plan"] = plan
        rec["chat"] = _read_chat(chat_path)
        rec["plan_check"] = validate_plan(plan)
        info = _link_info(line_dir, entry_id, note, plan)
        rec["links"] = info["links"]
        rec["backlinks"] = info["backlinks"]
    return rec


def extract_links(text: str) -> list[dict[str, str]]:
    """提取正文中的记事本内链 [标题](notebook:<line>/<entry>)，去重保序。"""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in _LINK_RE.finditer(str(text or "")):
        try:
            line_id, entry_id = parse_ref(m.group(2).strip())
        except ValueError:
            continue
        ref = f"{line_id}/{entry_id}"
        if ref in seen:
            continue
        seen.add(ref)
        out.append({"ref": ref, "title": m.group(1).strip() or ref})
    return out


def _scan_entries(base: Path) -> list[dict[str, str]]:
    """只读扫描全部业务线条目（标题 + 笔记/方案正文），用于解析内链与反链。"""
    out: list[dict[str, str]] = []
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        if not d.is_dir() or d.name.startswith(".") or not _ID_RE.match(d.name):
            continue
        lp = d / LINE_FILE
        if not lp.is_file():
            continue
        try:
            line_meta, _ = parse_frontmatter(lp.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        line_name = str((line_meta or {}).get("name") or d.name).strip()
        for p in sorted(d.glob("*.md")):
            if p.name == LINE_FILE or p.name.endswith(PLAN_SUFFIX) or p.name.startswith("."):
                continue
            try:
                entry_id = validate_entry_id(p.stem)
                meta, body = parse_frontmatter(p.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            plan_path = d / f"{entry_id}{PLAN_SUFFIX}"
            plan_text = ""
            if plan_path.is_file():
                try:
                    plan_text = plan_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    plan_text = ""
            out.append({
                "ref": f"{d.name}/{entry_id}",
                "line_id": d.name,
                "line_name": line_name,
                "entry_id": entry_id,
                "title": str((meta or {}).get("title") or entry_id).strip(),
                "text": f"{body}\n{plan_text}",
            })
    return out


def _link_info(line_dir: Path, entry_id: str, note: str, plan: str) -> dict[str, Any]:
    entries = _scan_entries(line_dir.parent)
    by_ref = {e["ref"]: e for e in entries}
    links: list[dict[str, Any]] = []
    for item in extract_links(f"{note}\n{plan}"):
        line_id, target_id = parse_ref(item["ref"])
        target = by_ref.get(item["ref"])
        links.append({
            "ref": item["ref"],
            "title": item["title"],
            "target_title": target["title"] if target else "",
            "target_line_name": target["line_name"] if target else "",
            "line_id": line_id,
            "entry_id": target_id,
            "exists": bool(target),
        })
    my_ref = f"{line_dir.name}/{entry_id}"
    backlinks: list[dict[str, Any]] = []
    for e in entries:
        if e["ref"] == my_ref:
            continue
        for item in extract_links(e["text"]):
            if item["ref"] == my_ref:
                backlinks.append({
                    "ref": e["ref"],
                    "title": e["title"],
                    "target_title": item["title"],
                    "line_id": e["line_id"],
                    "line_name": e["line_name"],
                    "entry_id": e["entry_id"],
                    "exists": True,
                })
                break
    return {"links": links, "backlinks": backlinks}


def _entry_index_prompt(base: Path, exclude_ref: str = "", limit: int = 80) -> str:
    entries = [e for e in _scan_entries(base) if e["ref"] != exclude_ref][:limit]
    if not entries:
        return ""
    lines = [f"- {e['ref']} 《{e['title']}》（业务线：{e['line_name']}）" for e in entries]
    return "条目索引（引用时只能从这里选）：\n" + "\n".join(lines)


def list_entries(line_dir: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for p in line_dir.glob("*.md"):
        if p.name == LINE_FILE or p.name.endswith(PLAN_SUFFIX) or p.name.startswith("."):
            continue
        try:
            rec = _read_entry(line_dir, p.stem, with_body=False)
        except (OSError, ValueError, FileNotFoundError):
            continue
        md_path = p
        try:
            _, body = parse_frontmatter(md_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            body = ""
        rec["preview"] = body.strip().replace("\n", " ")[:120]
        entries.append(rec)
    return sorted(entries, key=lambda e: (e.get("created_at") or "", e["id"]), reverse=True)


def _read_line_with_entries(path: Path) -> dict[str, Any]:
    line = _read_line(path)
    line["entries"] = list_entries(path.parent)
    return line


def list_lines(*, project_root: str = "", root: Path | None = None) -> list[dict[str, Any]]:
    base = root or resolve_root(project_root)
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for d in sorted(base.iterdir()):
        if not d.is_dir() or d.name.startswith(".") or not _ID_RE.match(d.name):
            continue
        lp = d / LINE_FILE
        if not lp.is_file():
            continue
        try:
            out.append(_read_line_with_entries(lp))
        except OSError:
            continue
    return sorted(out, key=lambda line: (line["name"], line["id"]))


def get_line(line_id: str, *, project_root: str = "", root: Path | None = None) -> dict[str, Any]:
    base = root or resolve_root(project_root)
    d = _line_dir(base, line_id)
    lp = d / LINE_FILE
    if not lp.is_file():
        raise FileNotFoundError(f"业务线不存在: {line_id}")
    return _read_line_with_entries(lp)


def _auto_line_id(root: Path, name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", str(name or "").lower()).strip("-")[:32]
    cand = slug or f"line-{uuid.uuid4().hex[:6]}"
    base = cand
    i = 2
    while (root / cand).exists():
        cand = f"{base}-{i}"
        i += 1
    return cand


def save_line(
    line_id: str,
    *,
    name: str = "",
    description: str = "",
    body: str = "",
    project_root: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    base = root or resolve_root(project_root)
    lid = validate_line_id(line_id) if str(line_id or "").strip() else _auto_line_id(base, name)
    d = base / lid
    d.mkdir(parents=True, exist_ok=True)
    meta = {
        "name": str(name or "").strip() or lid,
        "description": str(description or "").strip(),
    }
    _write_frontmatter(d / LINE_FILE, meta, body)
    return get_line(lid, root=base)


def update_line(
    line_id: str,
    *,
    name: str = "",
    description: str = "",
    body: str = "",
    project_root: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    base = root or resolve_root(project_root)
    lid = validate_line_id(line_id)
    if not (base / lid / LINE_FILE).is_file():
        raise FileNotFoundError(f"业务线不存在: {line_id}")
    return save_line(lid, name=name, description=description, body=body, root=base)


def delete_line(line_id: str, *, project_root: str = "", root: Path | None = None) -> bool:
    base = root or resolve_root(project_root)
    try:
        d = _line_dir(base, line_id)
    except ValueError:
        return False
    if not d.is_dir():
        return False
    shutil.rmtree(d)
    return True


# ═══════════════════════════════════════════════════════════════════
# 需求条目（时间线）
# ═══════════════════════════════════════════════════════════════════

def get_entry(
    line_id: str,
    entry_id: str,
    *,
    project_root: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    base = root or resolve_root(project_root)
    d = _line_dir(base, line_id)
    if not (d / LINE_FILE).is_file():
        raise FileNotFoundError(f"业务线不存在: {line_id}")
    return _read_entry(d, entry_id, with_body=True)


def _new_entry_id(line_dir: Path) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    while True:
        eid = f"{stamp}-{uuid.uuid4().hex[:4]}"
        if not (line_dir / f"{eid}.md").exists():
            return eid


def create_entry(
    line_id: str,
    *,
    title: str = "",
    note: str = "",
    change_type: str = "new",
    project_root: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    base = root or resolve_root(project_root)
    d = _line_dir(base, line_id)
    if not (d / LINE_FILE).is_file():
        raise FileNotFoundError(f"业务线不存在: {line_id}")
    eid = _new_entry_id(d)
    now = _now()
    meta = {
        "title": str(title or "").strip() or "未命名需求",
        "created_at": now,
        "updated_at": now,
        "change_type": _normalize_change_type(change_type),
        "sessions": [],
    }
    _write_frontmatter(d / f"{eid}.md", meta, note)
    return _read_entry(d, eid, with_body=True)


def update_entry(
    line_id: str,
    entry_id: str,
    *,
    title: str | None = None,
    note: str | None = None,
    change_type: str | None = None,
    plan: str | None = None,
    project_root: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    base = root or resolve_root(project_root)
    d = _line_dir(base, line_id)
    if not (d / LINE_FILE).is_file():
        raise FileNotFoundError(f"业务线不存在: {line_id}")
    md_path, plan_path, _ = _entry_paths(d, entry_id)
    if not md_path.is_file():
        raise FileNotFoundError(f"需求条目不存在: {entry_id}")
    raw = md_path.read_text(encoding="utf-8", errors="replace")
    meta, body = parse_frontmatter(raw)
    meta = dict(meta) if isinstance(meta, dict) else {}
    if title is not None:
        meta["title"] = str(title).strip() or meta.get("title") or entry_id
    if note is not None:
        body = str(note).strip()
    if change_type is not None:
        meta["change_type"] = _normalize_change_type(change_type)
    meta["created_at"] = str(meta.get("created_at") or _now())
    meta["updated_at"] = _now()
    meta.setdefault("sessions", [])
    _write_frontmatter(md_path, meta, body)
    if plan is not None:
        if str(plan).strip():
            plan_path.write_text(str(plan).strip() + "\n", encoding="utf-8")
        elif plan_path.is_file():
            plan_path.unlink()
    return _read_entry(d, entry_id, with_body=True)


def delete_entry(
    line_id: str,
    entry_id: str,
    *,
    project_root: str = "",
    root: Path | None = None,
) -> bool:
    base = root or resolve_root(project_root)
    try:
        d = _line_dir(base, line_id)
        md_path, plan_path, chat_path = _entry_paths(d, entry_id)
    except ValueError:
        return False
    if not md_path.is_file():
        return False
    for p in (md_path, plan_path, chat_path):
        if p.is_file():
            p.unlink()
    return True


def link_session(
    line_id: str,
    entry_id: str,
    thread_id: str,
    *,
    project_root: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    base = root or resolve_root(project_root)
    d = _line_dir(base, line_id)
    if not (d / LINE_FILE).is_file():
        raise FileNotFoundError(f"业务线不存在: {line_id}")
    md_path, _, _ = _entry_paths(d, entry_id)
    if not md_path.is_file():
        raise FileNotFoundError(f"需求条目不存在: {entry_id}")
    raw = md_path.read_text(encoding="utf-8", errors="replace")
    meta, body = parse_frontmatter(raw)
    meta = dict(meta) if isinstance(meta, dict) else {}
    sessions = [s for s in (meta.get("sessions") or []) if isinstance(s, dict)]
    tid = str(thread_id or "").strip()
    if tid and not any(str(s.get("thread_id") or "") == tid for s in sessions):
        sessions.append({"thread_id": tid, "created_at": _now()})
    meta["sessions"] = sessions
    meta["updated_at"] = _now()
    _write_frontmatter(md_path, meta, body)
    return _read_entry(d, entry_id, with_body=True)


def entry_content(entry: dict[str, Any]) -> str:
    plan = str(entry.get("plan") or "").strip()
    if plan:
        return plan
    return str(entry.get("note") or "").strip()


def resolve_ref_content(
    ref: str,
    *,
    project_root: str = "",
    root: Path | None = None,
) -> tuple[dict[str, Any], str]:
    line_id, entry_id = parse_ref(ref)
    entry = get_entry(line_id, entry_id, project_root=project_root, root=root)
    text = entry_content(entry)
    if not text:
        raise ValueError("记事本条目没有可注入的方案或笔记内容")
    return entry, text


# ═══════════════════════════════════════════════════════════════════
# 方案校验（确定性，不依赖提示词自觉）
# ═══════════════════════════════════════════════════════════════════

def _canonical_section(heading: str) -> str:
    h = _NUM_PREFIX_RE.sub("", str(heading or "").strip())
    for req in PLAN_SECTIONS:
        if h == req or req in h:
            return req
    return h


def _split_sections(text: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for line in str(text or "").splitlines():
        m = _HEADING_RE.match(line)
        if m:
            if current is not None:
                sections[current] = "\n".join(buf).strip()
            current = _canonical_section(m.group(1))
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = "\n".join(buf).strip()
    return sections


def validate_plan(text: str) -> dict[str, Any]:
    """校验方案是否包含六个必备章节且无占位符；仅提示，不作为强制门禁。"""
    plan = str(text or "").strip()
    if not plan:
        return {"ok": False, "missing": list(PLAN_SECTIONS), "placeholders": []}
    sections = _split_sections(plan)
    missing: list[str] = []
    placeholders: list[str] = []
    for req in PLAN_SECTIONS:
        body = sections.get(req, "")
        if not body:
            missing.append(req)
        elif _PLACEHOLDER_RE.search(body):
            placeholders.append(req)
    return {"ok": not missing and not placeholders, "missing": missing, "placeholders": placeholders}


# ═══════════════════════════════════════════════════════════════════
# 拷问对话 & 方案生成（可选）
# ═══════════════════════════════════════════════════════════════════

def _read_chat(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict) and rec.get("role") in ("user", "assistant") and rec.get("content"):
            out.append({
                "role": rec["role"],
                "content": str(rec["content"]),
                "at": str(rec.get("at") or ""),
            })
    return out


def _append_chat(path: Path, role: str, content: str) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"role": role, "content": content, "at": _now()}, ensure_ascii=False) + "\n")


def _strip_fences(text: str) -> str:
    t = str(text or "").strip()
    m = re.match(r"^```(?:markdown|md)?\s*\n(.*?)\n```\s*$", t, re.S)
    return m.group(1).strip() if m else t


def _entry_context(entry: dict[str, Any], base: Path | None = None) -> str:
    parts = [
        f"业务线：{entry.get('line_id')}",
        f"需求条目标题：{entry.get('title')}",
        f"变更类型：{entry.get('change_type')}",
        "\n# 当前原始笔记\n" + (str(entry.get("note") or "").strip() or "（空）"),
    ]
    plan = str(entry.get("plan") or "").strip()
    if plan:
        parts.append("\n# 当前方案\n" + plan)
    if base is not None:
        index = _entry_index_prompt(base, f"{entry.get('line_id')}/{entry.get('id')}")
        if index:
            parts.append("\n# " + index)
    return "\n".join(parts)


def _history_messages(chat: list[dict[str, Any]], limit: int = 30) -> list[Any]:
    from langchain_core.messages import AIMessage, HumanMessage

    msgs: list[Any] = []
    for turn in chat[-limit:]:
        cls = HumanMessage if turn.get("role") == "user" else AIMessage
        msgs.append(cls(content=str(turn.get("content") or "")))
    return msgs


async def chat_entry(
    line_id: str,
    entry_id: str,
    message: str,
    *,
    project_root: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    msg = str(message or "").strip()
    if not msg:
        raise ValueError("消息不能为空")
    base = root or resolve_root(project_root)
    d = _line_dir(base, line_id)
    if not (d / LINE_FILE).is_file():
        raise FileNotFoundError(f"业务线不存在: {line_id}")
    entry = _read_entry(d, entry_id, with_body=True)
    _, _, chat_path = _entry_paths(d, entry_id)
    chat_history = _history_messages(entry["chat"])
    system_prompt = CHAT_SYSTEM_PROMPT + "\n\n" + _entry_context(entry, base)
    meta: dict[str, Any] = {}
    from . import llm_agent
    from .llm_client import invoke_text

    with llm_agent.task_scope(f"notebook:{line_id}/{entry_id}"):
        reply = await invoke_text(system_prompt, msg, chat_history=chat_history, meta=meta)
    reply = str(reply or "").strip()
    _append_chat(chat_path, "user", msg)
    _append_chat(chat_path, "assistant", reply)
    return {"reply": reply, "mock": bool(meta.get("mock")), "chat": _read_chat(chat_path)}


async def generate_plan(
    line_id: str,
    entry_id: str,
    *,
    project_root: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    base = root or resolve_root(project_root)
    d = _line_dir(base, line_id)
    if not (d / LINE_FILE).is_file():
        raise FileNotFoundError(f"业务线不存在: {line_id}")
    entry = _read_entry(d, entry_id, with_body=True)
    md_path, plan_path, _ = _entry_paths(d, entry_id)
    chat_history = _history_messages(entry["chat"])
    system_prompt = PLAN_SYSTEM_PROMPT + "\n\n" + _entry_context(entry, base)
    meta: dict[str, Any] = {}
    from . import llm_agent
    from .llm_client import invoke_text

    with llm_agent.task_scope(f"notebook-plan:{line_id}/{entry_id}"):
        out = await invoke_text(
            system_prompt,
            "请基于需求笔记和澄清对话生成最终需求方案。",
            chat_history=chat_history,
            meta=meta,
        )
    plan = _strip_fences(str(out or ""))
    if plan:
        plan_path.write_text(plan + "\n", encoding="utf-8")
        raw = md_path.read_text(encoding="utf-8", errors="replace")
        fm, body = parse_frontmatter(raw)
        fm = dict(fm) if isinstance(fm, dict) else {}
        fm["updated_at"] = _now()
        _write_frontmatter(md_path, fm, body)
    return {
        "plan": plan,
        "plan_check": validate_plan(plan),
        "mock": bool(meta.get("mock")),
    }


__all__ = [
    "CHANGE_TYPES",
    "PLAN_SECTIONS",
    "chat_entry",
    "create_entry",
    "delete_entry",
    "delete_line",
    "entry_content",
    "extract_links",
    "generate_plan",
    "get_entry",
    "get_line",
    "link_session",
    "list_lines",
    "parse_ref",
    "resolve_ref_content",
    "resolve_root",
    "save_line",
    "update_entry",
    "update_line",
    "validate_entry_id",
    "validate_line_id",
    "validate_plan",
]
