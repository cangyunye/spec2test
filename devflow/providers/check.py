"""P2 CodeProvider 后端自检：探测 codegraph / archify / opencode / pi 可用性。

用法（CLI）：
    devflow check-providers [--project-root <path>]

对外：
  - probe_codegraph(project_root)  → dict
  - probe_archify()                → dict
  - probe_opencode()               → dict
  - probe_pi()                     → dict
  - check_providers_all(project_root) → list[dict]（统一 {name, ok, detail, ...}）

统一报告字段：
  name / ok / detail；各 probe 可附带专有字段（bin_ok / index_ok / node_ok ...）
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from ..config import settings


def probe_codegraph(project_root: str) -> dict[str, Any]:
    """探测 codegraph 二进制 + .codegraph/ 索引。"""
    bin_path = shutil.which("codegraph")
    if bin_path is None:
        return {
            "name": "codegraph",
            "ok": False,
            "detail": "codegraph 二进制未找到，请执行官方安装脚本",
            "bin_ok": False,
            "index_ok": False,
        }
    index_ok = (Path(project_root) / ".codegraph").exists()
    return {
        "name": "codegraph",
        "ok": index_ok,
        "detail": (
            f"二进制: {bin_path}; 索引: "
            + ("✓ 已 init" if index_ok else "✗ 缺少 .codegraph/（请先 codegraph init）")
        ),
        "bin_ok": True,
        "index_ok": index_ok,
    }


def probe_archify() -> dict[str, Any]:
    """探测 node + npx（Archify 依赖）。"""
    node_bin = shutil.which("node")
    npx_bin = shutil.which("npx")
    ok = node_bin is not None and npx_bin is not None
    return {
        "name": "archify",
        "ok": ok,
        "detail": (
            f"node: {node_bin or '✗ 未找到'}; npx: {npx_bin or '✗ 未找到'}"
            + ("；可渲染 HTML/SVG/PNG" if ok else "；缺少依赖将自动回退 Mermaid")
        ),
        "node_ok": node_bin is not None,
        "npx_ok": npx_bin is not None,
    }


async def probe_opencode() -> dict[str, Any]:
    """探测 OpenCode：ACP 握手 + 临时会话读 configOptions（登录/能力/模型）。

    不再探测 HTTP 端口——OpenCode 只走 ACP，凭据由 opencode 本体管理。
    """
    import asyncio

    from ..agent_runtime import probe_agent

    return await asyncio.to_thread(probe_agent, "opencode")


def probe_pi() -> dict[str, Any]:
    """探测 pi CLI（shutil.which 轻量检查）。"""
    bin_path = shutil.which(settings.PI_BIN or "pi")
    if bin_path is None:
        return {
            "name": "pi",
            "ok": False,
            "detail": "pi CLI 未找到（npm install -g @mariozechner/pi-coding-agent）",
            "bin_ok": False,
        }
    model = settings.PI_MODEL or "（pi 登录的默认模型，可用 PI_MODEL 指定）"
    return {
        "name": "pi",
        "ok": True,
        "detail": (
            f"pi: {bin_path}; 模型: {model}; 交互能力: 无（权限只能工具白名单）；"
            "`pi auth check` 只校验凭据存在、不校验有效期，真实可用性需一次试跑"
        ),
        "bin_ok": True,
    }


def check_providers_all(project_root: str = ".") -> list[dict[str, Any]]:
    """汇总各后端的探测报告（opencode 为 async，做同步包装）。"""
    import asyncio

    reports = [
        probe_codegraph(project_root),
        probe_archify(),
        asyncio.run(probe_opencode()),
        probe_pi(),
    ]
    return reports
