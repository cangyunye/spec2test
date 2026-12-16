"""代码仓库库（全局独立配置，不与部署环境绑定）。

一个仓库 = 一份 Markdown（YAML 头部 + 说明正文）：
    name / local_path / git_url / apps
分支不写在仓库配置里——分支由需求/会话绑定时由用户显式指定（git 源必填；本地是
Git 仓库时也必填并与实际分支核对，不自动探测/不默认 main）。

路径：DEVFLOW_REPOS_ROOT > <project_root>/.repos（存在时）> checkpoint 同级 data/repos。
git 源按 (repo_url, branch) 拉取到 data/code_sources/<id>-<hash> 缓存供只读分析。
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

from .config import settings

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def resolve_root(project_root: str = "") -> Path:
    env_root = os.getenv("DEVFLOW_REPOS_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser()
    if project_root:
        cand = Path(project_root).expanduser() / ".repos"
        if cand.is_dir():
            return cand
    return settings.CHECKPOINT_SQLITE_PATH.parent / "repos"


def validate_repo_id(repo_id: str) -> str:
    rid = str(repo_id or "").strip()
    if not rid or not _ID_RE.match(rid) or rid.startswith("."):
        raise ValueError("仓库 id 非法：仅限字母数字开头、含字母数字 _ . -")
    return rid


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


def _normalize_meta(meta: dict[str, Any] | None, repo_id: str = "") -> dict[str, Any]:
    m = meta or {}
    return {
        "name": str(m.get("name") or repo_id or "未命名仓库").strip(),
        "local_path": str(m.get("local_path") or "").strip(),
        "git_url": str(m.get("git_url") or "").strip(),
        "apps": _list_val(m.get("apps")),
    }


def render_repo_doc(meta: dict[str, Any], body: str = "", repo_id: str = "") -> str:
    m = _normalize_meta(meta, repo_id)
    header = yaml.safe_dump(m, allow_unicode=True, sort_keys=False).strip()
    text = str(body or "").strip()
    return f"---\n{header}\n---\n\n{text}\n" if text else f"---\n{header}\n---\n"


def _repo_path(repo_id: str, root: Path) -> Path:
    return root / f"{validate_repo_id(repo_id)}.md"


def _read_repo(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    meta, body = _parse_frontmatter(raw)
    meta = _normalize_meta(meta, path.stem)
    return {"id": path.stem, **meta, "body": body, "raw": raw, "path": str(path)}


def list_repos(project_root: str = "", root: Path | None = None) -> list[dict[str, Any]]:
    base = root or resolve_root(project_root)
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(base.glob("*.md")):
        if p.name.startswith("."):
            continue
        try:
            rec = _read_repo(p)
        except OSError:
            continue
        out.append({k: rec[k] for k in ("id", "name", "local_path", "git_url", "apps", "path")})
    return sorted(out, key=lambda r: (r["name"], r["id"]))


def get_repo(repo_id: str, project_root: str = "", root: Path | None = None) -> dict[str, Any] | None:
    try:
        path = _repo_path(repo_id, root or resolve_root(project_root))
    except ValueError:
        return None
    if not path.is_file():
        return None
    return _read_repo(path)


def save_repo(
    repo_id: str,
    *,
    name: str = "",
    local_path: str = "",
    git_url: str = "",
    apps: list[str] | str | None = None,
    description: str = "",
    project_root: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    rid = validate_repo_id(repo_id)
    base = root or resolve_root(project_root)
    meta = _normalize_meta(
        {"name": name or rid, "local_path": local_path, "git_url": git_url, "apps": apps or []},
        rid,
    )
    if not meta["local_path"] and not meta["git_url"]:
        raise ValueError("仓库至少需要提供本地路径 local_path 或 Git 地址 git_url 之一")
    path = _repo_path(rid, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_repo_doc(meta, description, rid), encoding="utf-8")
    return _read_repo(path)


def delete_repo(repo_id: str, project_root: str = "", root: Path | None = None) -> bool:
    try:
        path = _repo_path(repo_id, root or resolve_root(project_root))
    except ValueError:
        return False
    if not path.is_file():
        return False
    path.unlink()
    return True


def _git(args: list[str], cwd: str | None = None, timeout: float = 120) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _local_branch(path: Path) -> str:
    rc, out, _ = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=str(path), timeout=30)
    if rc != 0:
        return ""
    return out.strip()


def materialize_repo_source(
    repo: dict[str, Any],
    *,
    source: str = "local",
    branch: str = "",
    cache_root: Path | None = None,
    git_timeout: float = 120,
) -> dict[str, Any]:
    """按绑定把仓库解析成可用分析根目录。

    - local：本地路径必须存在；是 Git 仓库时 branch 必填且必须与实际分支一致；
      非 Git 目录 branch 必须为空。
    - git：branch 必填；按 repo_url + 显式 branch 拉取到只读缓存目录。
    返回 {repo_id, name, source, branch, root, readonly, apps, local_path, git_url, error}。
    """
    repo_id = str(repo.get("id") or "")
    name = str(repo.get("name") or repo_id)
    src = str(source or "local").strip().lower()
    br = str(branch or "").strip()
    if src not in ("local", "git"):
        raise ValueError(f"仓库 {repo_id} 的 source 只支持 local / git（收到 {source!r}）")
    out: dict[str, Any] = {
        "repo_id": repo_id,
        "name": name,
        "source": src,
        "branch": br,
        "root": "",
        "readonly": src == "git",
        "apps": list(repo.get("apps") or []),
        "local_path": str(repo.get("local_path") or ""),
        "git_url": str(repo.get("git_url") or ""),
        "error": "",
    }
    if src == "local":
        lp = str(repo.get("local_path") or "").strip()
        if not lp:
            raise ValueError(f"仓库 {repo_id} 没有配置 local_path，不能以 local 来源启用")
        p = Path(lp).expanduser()
        if not p.is_dir():
            raise ValueError(f"仓库 {repo_id} 的本地路径不存在：{lp}")
        is_git = (p / ".git").exists()
        if is_git:
            if not br:
                raise ValueError(
                    f"仓库 {repo_id} 的本地目录是 Git 仓库，必须显式指定 branch（不会自动使用当前分支）"
                )
            actual = _local_branch(p)
            if not actual:
                raise ValueError(f"仓库 {repo_id} 无法读取当前 Git 分支（可能处于 detached HEAD），请切到显式分支后重试")
            if actual != br:
                raise ValueError(
                    f"仓库 {repo_id} 本地实际分支为 {actual}，与显式指定的 branch={br} 不一致"
                )
        elif br:
            raise ValueError(f"仓库 {repo_id} 的本地目录不是 Git 仓库，branch 应留空（收到 {br!r}）")
        out["root"] = str(p.resolve())
        return out

    # git 源
    url = str(repo.get("git_url") or "").strip()
    if not url:
        raise ValueError(f"仓库 {repo_id} 没有配置 git_url，不能以 git 来源启用")
    if not br:
        raise ValueError(f"仓库 {repo_id} 以 git 来源启用时必须显式指定 branch（不自动默认 main/HEAD）")
    base = cache_root or (settings.CHECKPOINT_SQLITE_PATH.parent / "code_sources")
    key = hashlib.sha256(f"{url}|{br}".encode("utf-8")).hexdigest()[:16]
    dest = (Path(base) / f"{repo_id}-{key}").resolve()
    try:
        if not (dest / ".git").exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            rc, _out, err = _git(
                ["clone", "--depth", "1", "--branch", br, "--single-branch", url, str(dest)],
                timeout=git_timeout,
            )
            if rc != 0:
                raise RuntimeError(err or "git clone 失败")
        else:
            rc, _out, err = _git(["fetch", "--depth", "1", "origin", br], cwd=str(dest), timeout=git_timeout)
            if rc != 0:
                raise RuntimeError(err or "git fetch 失败")
            rc, _out, err = _git(["checkout", "-B", br, "FETCH_HEAD"], cwd=str(dest), timeout=git_timeout)
            if rc != 0:
                raise RuntimeError(err or "git checkout 失败")
        out["root"] = str(dest)
    except Exception as e:  # noqa: BLE001 - 拉取失败记录下来，不伪装成功
        out["error"] = f"git 拉取失败（{br}）：{str(e)[:240]}"
    return out


__all__ = [
    "delete_repo",
    "get_repo",
    "list_repos",
    "materialize_repo_source",
    "render_repo_doc",
    "resolve_root",
    "save_repo",
    "validate_repo_id",
]
