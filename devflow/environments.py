"""部署环境文档库（全局 Markdown，类似 AGENTS.md 的主索引）。

一个环境 = 一份 Markdown：YAML 头部说明「大概是什么」（name/kind/platforms/
services/apps），正文用自然语言写服务连接（SSH / Web 目标 / 数据库…）、应用与
进程启动指引、业务启动指引、注意事项。环境文档不包含代码仓库/分支信息——代码源
是独立的仓库库，在需求会话里单独绑定。

路径：DEVFLOW_ENVIRONMENTS_ROOT > <project_root>/.environments（存在时）>
      checkpoint 同级 data/environments（全局）。
用户可粘贴自然语言，由内置规范（skills/environment-normalize.md）经 Agent 补全为
标准 Markdown；Agent 不可用时确定性最小化包裹（不编造连接信息）。
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path
from typing import Any

import yaml

from .config import settings

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_KINDS = ("test", "dev", "shared")
_SKILL_PATH = Path(__file__).resolve().parent / "skills" / "environment-normalize.md"

_FALLBACK_SKILL = """你是部署环境文档整理助手。把用户提供的自然语言环境说明整理为 Markdown：
文件必须以 YAML frontmatter 开头（name/kind/platforms/services/apps），正文按服务连接、
应用与进程启动指引、业务启动指引、注意事项组织。只能整理用户给的信息，不要编造 IP、
地址、账号或未提到的服务；不要写代码仓库/分支。只输出 Markdown 本身。"""


def resolve_root(project_root: str = "") -> Path:
    env_root = os.getenv("DEVFLOW_ENVIRONMENTS_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser()
    if project_root:
        cand = Path(project_root).expanduser() / ".environments"
        if cand.is_dir():
            return cand
    return settings.CHECKPOINT_SQLITE_PATH.parent / "environments"


def validate_id(env_id: str) -> str:
    eid = str(env_id or "").strip()
    if not eid or not _ID_RE.match(eid) or eid.startswith("."):
        raise ValueError("环境 id 非法：仅限字母数字开头、含字母数字 _ . -")
    return eid


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    lines = str(text or "").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, str(text or "").strip()
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            raw = "\n".join(lines[1:i])
            body = "\n".join(lines[i + 1:]).strip()
            try:
                meta = yaml.safe_load(raw) or {}
            except yaml.YAMLError:
                return {}, str(text or "").strip()
            return (meta if isinstance(meta, dict) else {}), body
    return {}, str(text or "").strip()


def _list_val(v: Any) -> list[str]:
    if isinstance(v, str):
        items = [x.strip() for x in re.split(r"[,，、\n]", v)]
    elif isinstance(v, (list, tuple)):
        items = [str(x).strip() for x in v]
    else:
        items = []
    return [x for x in items if x]


def normalize_meta(meta: dict[str, Any] | None, *, fallback_name: str = "") -> dict[str, Any]:
    m = meta or {}
    name = str(m.get("name") or fallback_name or "未命名环境").strip()
    kind = str(m.get("kind") or "shared").strip().lower()
    if kind not in _KINDS:
        kind = "shared"
    return {
        "name": name,
        "kind": kind,
        "platforms": _list_val(m.get("platforms")),
        "services": _list_val(m.get("services")),
        "apps": _list_val(m.get("apps")),
    }


def render_environment_doc(meta: dict[str, Any], body: str) -> str:
    m = normalize_meta(meta)
    header = yaml.safe_dump(m, allow_unicode=True, sort_keys=False).strip()
    text = str(body or "").strip()
    return f"---\n{header}\n---\n\n{text}\n" if text else f"---\n{header}\n---\n"


def _env_path(env_id: str, root: Path) -> Path:
    return root / f"{validate_id(env_id)}.md"


def _read_env(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    meta, body = _parse_frontmatter(raw)
    meta = normalize_meta(meta, fallback_name=path.stem)
    return {
        "id": path.stem,
        "name": meta["name"],
        "kind": meta["kind"],
        "platforms": meta["platforms"],
        "services": meta["services"],
        "apps": meta["apps"],
        "body": body,
        "raw": raw,
        "path": str(path),
    }


def list_environments(project_root: str = "", root: Path | None = None) -> list[dict[str, Any]]:
    base = root or resolve_root(project_root)
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(base.glob("*.md")):
        if p.name.startswith("."):
            continue
        try:
            rec = _read_env(p)
        except OSError:
            continue
        out.append({k: rec[k] for k in ("id", "name", "kind", "platforms", "services", "apps", "path")})
    return sorted(out, key=lambda r: (r["name"], r["id"]))


def get_environment(env_id: str, project_root: str = "", root: Path | None = None) -> dict[str, Any] | None:
    try:
        path = _env_path(env_id, root or resolve_root(project_root))
    except ValueError:
        return None
    if not path.is_file():
        return None
    return _read_env(path)


def save_environment(
    env_id: str,
    content: str,
    *,
    project_root: str = "",
    root: Path | None = None,
    name: str = "",
) -> dict[str, Any]:
    base = root or resolve_root(project_root)
    path = _env_path(env_id, base)
    raw = str(content or "")
    meta, body = _parse_frontmatter(raw)
    if not raw.lstrip().startswith("---"):
        meta, body = {}, raw.strip()
    meta = normalize_meta(meta, fallback_name=name or env_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_environment_doc(meta, body), encoding="utf-8")
    return _read_env(path)


def delete_environment(env_id: str, project_root: str = "", root: Path | None = None) -> bool:
    try:
        path = _env_path(env_id, root or resolve_root(project_root))
    except ValueError:
        return False
    if not path.is_file():
        return False
    path.unlink()
    return True


def _skill_text() -> str:
    try:
        return _SKILL_PATH.read_text(encoding="utf-8")
    except OSError:
        return _FALLBACK_SKILL


def _guess_meta(text: str, env_id: str = "", name: str = "") -> dict[str, Any]:
    low = str(text or "").lower()
    kind = "shared"
    if "测试" in low or "qa" in low or "test" in low:
        kind = "test"
    if "开发" in low or "dev" in low:
        kind = "dev" if kind == "shared" or "测试" not in low and "test" not in low else kind
    platforms: list[str] = []
    if "windows" in low or "win10" in low or "win11" in low:
        platforms.append("windows")
    if "linux" in low or "ubuntu" in low or "centos" in low:
        platforms.append("linux")
    if "macos" in low or "darwin" in low:
        platforms.append("macos")
    services: list[str] = []
    if "ssh" in low:
        services.append("ssh")
    if any(k in low for k in ("http://", "https://", "web", "浏览器", "browser")):
        services.append("web")
    if any(k in low for k in ("mysql", "postgres", "psql", "oracle", "sqlserver", "jdbc", "数据库", "database")):
        services.append("database")
    return normalize_meta(
        {"name": name or env_id or "未命名环境", "kind": kind, "platforms": platforms,
         "services": services, "apps": []},
        fallback_name=name or env_id or "未命名环境",
    )


def _strip_fences(text: str) -> str:
    t = str(text or "").strip()
    m = re.match(r"^```(?:markdown|md)?\s*\n(.*?)\n```\s*$", t, re.S)
    return m.group(1).strip() if m else t


async def normalize_environment_text(
    text: str, *, env_id: str = "", name: str = ""
) -> tuple[str, bool]:
    """自然语言 → 标准环境 Markdown。返回 (content, ai_normalized)。"""
    raw = str(text or "").strip()
    if raw.lstrip().startswith("---"):
        meta, body = _parse_frontmatter(raw)
        if meta:
            return render_environment_doc(normalize_meta(meta, fallback_name=name or env_id), body), False
    skill = _skill_text()
    meta_call: dict[str, Any] = {}
    try:
        from .llm_client import invoke_text

        out = await invoke_text(
            skill,
            f"环境 id：{env_id or '(未指定)'}\n环境名称提示：{name or '(未指定)'}\n\n用户自然语言原文：\n{raw}",
            meta=meta_call,
        )
        out = _strip_fences(out)
        parsed_meta, body = _parse_frontmatter(out)
        if not meta_call.get("mock") and parsed_meta and body.strip():
            return render_environment_doc(
                normalize_meta(parsed_meta, fallback_name=name or env_id), body
            ), True
    except Exception as e:  # noqa: BLE001 - Agent 不可用回退确定性包裹
        logger.warning("环境文档规范化失败，回退最小包裹：%s", e)
    meta = _guess_meta(raw, env_id=env_id, name=name)
    return render_environment_doc(meta, raw), False


def fingerprint(content: str) -> str:
    return hashlib.sha256(str(content or "").encode("utf-8")).hexdigest()


__all__ = [
    "delete_environment",
    "fingerprint",
    "get_environment",
    "list_environments",
    "normalize_environment_text",
    "normalize_meta",
    "render_environment_doc",
    "resolve_root",
    "save_environment",
    "validate_id",
]
