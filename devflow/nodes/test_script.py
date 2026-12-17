"""用例 → 可执行自动化测试脚本（按测试环境生成）。

用例回答「测什么」，这里回答「怎么自动跑」：
  - 本机 pytest / 脚本运行：生成 pytest 测试文件，test_run 直接在项目里执行；
  - 服务接口：生成 httpx 接口测试，BASE_URL 从环境变量读取（默认取档案里的服务地址）；
  - 远程环境：同样生成 pytest 套件，但随平台运行器（Windows .bat / Linux .sh）打包，
    由 test_run 按模式带原因跳过执行，脚本产物随导出带走；
  - 桌面 UI / 仅需求：不生成可自动执行的脚本（界面自动化需要专门框架），如实说明。

生成失败（模型不可用 / 输出不合规 / 语法错误）不伪造脚本：记录原因，test_run 退回
「跑项目现有测试」的旧行为，人工验收里能看到原因。

落盘位置：`<project_root>/.devflow_tests/`（点目录，pytest 默认不收集，test_run 显式指定）。
"""
from __future__ import annotations

# 模块名与节点函数名均以 test_ 开头，避免 pytest 误当测试用例收集
__test__ = False

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ..config import settings
from ..llm_client import invoke_json
from ..runbook import render_runbook_guidance
from ..schemas import has_project_code
from ..state import GlobalState
from ..testenv import (
    AUTOMATION_MODES,
    MODE_DESKTOP_UI,
    MODE_LOCAL_PYTEST,
    MODE_MANUAL,
    MODE_REMOTE,
    MODE_SCRIPT,
    MODE_SERVICE_API,
    banned_tools,
    derive_automation_mode,
    effective_encoding,
    effective_newline,
    render_env_guidance,
    service_endpoints,
)

logger = logging.getLogger(__name__)

SCRIPT_DIR = ".devflow_tests"
GENERATED_FILE = "test_generated.py"
_MAX_SCRIPT_CHARS = 60000

# 生成脚本里绝对不能出现的写法（交互 / 回显风险 / 被禁止的工具由档案再补）
_FORBIDDEN_TOKENS = ("input(", "sys.stdin", "getpass", "shell=True")


class _GeneratedFile(BaseModel):
    path: str = Field(description=f"固定为 {GENERATED_FILE}")
    content: str


class _ScriptBundle(BaseModel):
    files: list[_GeneratedFile] = Field(description="生成的文件（只允许一个 pytest 文件）")
    notes: list[str] | None = Field(default=None, description="生成说明 / 无法自动化的用例")


SYSTEM_PROMPT_SCRIPT = """你是测试自动化工程师。把给定的测试用例翻译成一个可直接运行的 pytest 测试文件。

硬性要求：
1. 只输出一个文件，path 固定为 "test_generated.py"；只写测试，不写/不改被测业务代码。
2. 只依赖标准库 + pytest；接口类测试可用 httpx。不要安装新依赖。
3. 禁止任何交互（input() / sys.stdin / getpass）；子进程调用禁止 shell=True 与交互式命令。
4. 每个用例映射为一个测试函数：函数名 test_tc_<用例编号，小写，非字母数字换下划线>；
   函数体按「前置 → 步骤 → 预期」写断言，断言可观察结果（返回值、退出码、输出、HTTP 状态与字段）。
5. 无法自动化的用例用 pytest.skip("原因: …")，绝不写成永远通过的空断言，也不要编造结果。
6. 测试数据自造、可重复运行；只操作测试数据；不连接生产库，不删除业务数据。
7. 严格遵守【测试环境档案】：编码口径、禁止事项（如禁用 PowerShell）、目标平台。
8. 输出 JSON：{"files": [{"path": "test_generated.py", "content": "…"}], "notes": ["…"]}，
   不要代码围栏，不要解释文字。
"""

_MODE_HINTS: dict[str, str] = {
    MODE_LOCAL_PYTEST: (
        "本机 pytest：测试在项目根目录运行，项目根已在 sys.path；可直接 import 被测模块，"
        "断言返回值 / 状态 / 落盘结果。"
    ),
    MODE_SCRIPT: (
        "脚本运行：被测对象是脚本 / 命令行程序；用 subprocess.run([...], capture_output=True, "
        "timeout=…) 运行并断言退出码、输出与落盘结果；禁止交互式命令。"
    ),
    MODE_SERVICE_API: (
        "服务接口测试：用 httpx 调用运行中的服务；BASE_URL 从环境变量 TEST_BASE_URL 读取，"
        "默认值用下面给出的服务地址；断言状态码与响应字段；不要假设能 import 服务内部函数。"
    ),
    MODE_REMOTE: (
        "远程环境（脚本带走执行）：代码仍是标准 pytest，不要写死本机路径；运行器会随包交付。"
    ),
}


def _cases_brief(cases: list[dict[str, Any]], limit: int = 60) -> str:
    lines: list[str] = []
    for c in cases[:limit]:
        cid = str(c.get("case_id") or c.get("test_symbol") or "?")
        parts = [f"[{cid}] {str(c.get('title') or '').strip()[:120]}"]
        for label, key in (("前置", "precondition"), ("步骤", "steps"), ("预期", "expected")):
            val = str(c.get(key) or "").strip()
            if val:
                parts.append(f"{label}：{val[:300]}")
        if len(parts) == 1:
            # 代码级用例（执行器已写测试代码）：给出符号与片段，供重新生成可执行脚本
            sym = str(c.get("test_symbol") or c.get("test_file") or "").strip()
            if sym:
                parts.append(f"已有测试代码：{sym[:120]}")
            snippet = str(c.get("code_snippet") or "").strip()
            if snippet:
                parts.append(f"片段：{snippet[:200]}")
        lines.append("- " + "｜".join(parts))
    if len(cases) > limit:
        lines.append(f"- …另有 {len(cases) - limit} 条用例未列出")
    return "\n".join(lines)


def _validate_bundle(
    bundle: _ScriptBundle, profile: dict[str, Any]
) -> tuple[list[dict[str, str]] | None, str | None]:
    """把模型产出校验成可落盘文件；不合规返回 (None, 原因)。"""
    files = [f for f in (bundle.files or []) if isinstance(f, _GeneratedFile)]
    if not files:
        return None, "模型没有产出任何文件"
    banned = banned_tools(profile)
    out: list[dict[str, str]] = []
    for f in files:
        path = str(f.path or "").strip().lstrip("./")
        if path != GENERATED_FILE:
            return None, f"只允许生成 {GENERATED_FILE}，模型给了 {path!r}"
        code = str(f.content or "")
        if not code.strip():
            return None, "生成的脚本内容为空"
        if len(code) > _MAX_SCRIPT_CHARS:
            return None, f"生成的脚本过大（{len(code)} 字符 > {_MAX_SCRIPT_CHARS}）"
        for token in _FORBIDDEN_TOKENS:
            if token in code:
                return None, f"生成的脚本包含禁止的写法：{token}"
        for tool in banned:
            if re.search(rf"(?<![\w-]){re.escape(tool)}(?![\w-])", code, re.IGNORECASE):
                return None, f"生成的脚本调用了档案里禁止的工具：{tool}"
        try:
            compile(code, path, "exec")
        except SyntaxError as e:
            return None, f"生成的脚本语法错误：{e.msg}（第 {e.lineno} 行）"
        out.append({"path": path, "content": code})
    return out, None


_CONFTEST = '''"""由 devflow 生成：把项目根加入 sys.path，让测试可以 import 被测模块。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
'''

_RUNNER_BAT = """@echo off\r
rem Generated by devflow: run the generated pytest suite in this folder.\r
cd /d "%~dp0"\r
python -m pytest -q\r
"""

_RUNNER_SH = """#!/bin/sh
# Generated by devflow: run the generated pytest suite in this folder.
cd "$(dirname "$0")"
python3 -m pytest -q
"""


def _readme(
    profile: dict[str, Any], mode: str, guidance: str, notes: list[str]
) -> str:
    mode_label = AUTOMATION_MODES.get(mode, {}).get("label", mode)
    enc, _ = effective_encoding(profile, None)
    newline, _ = effective_newline(profile, None)
    lines = [
        "# 自动化测试脚本（devflow 生成）",
        "",
        f"- 自动化模式：{mode_label}",
        f"- 编码口径：{enc} · 行尾：{newline}（Python 测试文件固定 UTF-8 / LF）",
        "",
        "## 运行",
        "",
        "- Windows：在本目录执行 `run_tests.bat`（或在 cmd 里 `python -m pytest -q`）",
        "- Linux / macOS：`sh run_tests.sh`",
        "- 依赖：Python 3 + pytest；接口用例另需 httpx（`pip install httpx`）",
        "",
        "## 说明",
        "",
        "- `test_generated.py`：由用例设计阶段产出，每个用例一个测试函数；",
        "- `conftest.py`：把项目根加入 sys.path（本机模式下测试可 import 被测模块）；",
        "- 无法自动化的用例在测试里以 `pytest.skip` 标注原因。",
    ]
    if notes:
        lines += ["", "## 生成备注", ""] + [f"- {n}" for n in notes]
    if guidance.strip():
        lines += ["", "## 测试环境档案", "", guidance.strip()]
    return "\n".join(lines) + "\n"


def _write_bundle(
    project_root: str,
    files: list[dict[str, str]],
    profile: dict[str, Any],
    mode: str,
    guidance: str,
    notes: list[str],
) -> dict[str, Any]:
    """落盘 pytest 套件 + conftest + 平台运行器 + README，返回产物元数据。"""
    sdir = Path(project_root) / SCRIPT_DIR
    sdir.mkdir(parents=True, exist_ok=True)
    written: list[dict[str, str]] = []
    for f in files:
        dest = sdir / f["path"]
        dest.write_text(f["content"], encoding="utf-8", newline="\n")
        written.append({"path": str(dest), "kind": "pytest", "encoding": "utf-8", "newline": "lf"})
    conftest = sdir / "conftest.py"
    conftest.write_text(_CONFTEST, encoding="utf-8", newline="\n")
    written.append({"path": str(conftest), "kind": "conftest", "encoding": "utf-8", "newline": "lf"})
    # 运行器只用 ASCII（cmd / sh 跨语言环境最稳），行尾按平台习惯
    bat = sdir / "run_tests.bat"
    bat.write_bytes(_RUNNER_BAT.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
    sh = sdir / "run_tests.sh"
    sh.write_bytes(_RUNNER_SH.encode("ascii"))
    try:
        sh.chmod(0o755)
    except OSError:
        pass
    readme = sdir / "README.md"
    readme.write_text(_readme(profile, mode, guidance, notes), encoding="utf-8")
    runners = [str(bat), str(sh)]
    written += [
        {"path": str(bat), "kind": "runner", "encoding": "ascii", "newline": "crlf"},
        {"path": str(sh), "kind": "runner", "encoding": "ascii", "newline": "lf"},
        {"path": str(readme), "kind": "readme", "encoding": "utf-8", "newline": "lf"},
    ]
    return {
        "generated": True,
        "mode": mode,
        "dir": str(sdir),
        "files": written,
        "runners": runners,
        "notes": notes,
        "error": None,
    }


def _skipped(mode: str, reason: str) -> dict[str, Any]:
    return {"generated": False, "mode": mode, "dir": None, "files": [],
            "runners": [], "notes": [], "reason": reason, "error": None}


async def _generate_async(state: GlobalState) -> dict[str, Any]:
    if not settings.TEST_SCRIPT_GEN_ENABLED:
        return {}
    req = state.get("requirement") or {}
    if not has_project_code(req):
        return {}
    report = state.get("test_report") or {}
    # 用例有两种形态：设计场景（title/steps/expected，LLM 直连）与代码级测试
    # （test_symbol/code_snippet，job provider 直接写测试）；两种都能作为脚本输入
    cases = [
        c for c in (report.get("test_cases") or [])
        if isinstance(c, dict) and any(
            str(c.get(k) or "").strip()
            for k in ("title", "steps", "expected", "test_symbol", "test_file", "code_snippet")
        )
    ]
    if not cases:
        return {}
    project_root = str(req.get("project_root") or "").strip()
    if not project_root or not Path(project_root).is_dir():
        return {"test_scripts": _skipped("", f"目标项目目录不可用：{project_root or '(空)'}，无法生成可执行脚本")}

    profile = state.get("env_profile") or {}
    preflight = state.get("env_preflight") or {}
    stack = ((preflight.get("detected") or {}).get("stack") or [])
    mode = derive_automation_mode(profile, has_code=True, stack=stack)
    if mode in (MODE_MANUAL, MODE_DESKTOP_UI):
        label = AUTOMATION_MODES.get(mode, {}).get("label", mode)
        return {"test_scripts": _skipped(mode, f"{label}：界面自动化需要专门框架，本轮不生成可自动执行的脚本")}
    if mode == MODE_SERVICE_API and not service_endpoints(profile):
        return {"test_scripts": _skipped(mode, "未提供服务访问地址，无法生成接口自动化脚本")}

    guidance = render_env_guidance(profile, preflight=preflight, has_code=True)
    runbook_guidance = render_runbook_guidance(state)
    if runbook_guidance:
        guidance = "\n\n".join(x for x in (guidance, runbook_guidance) if x)
    base_url = (service_endpoints(profile) or [""])[0]
    user_prompt = (
        "# 测试用例（来自用例设计阶段）\n"
        f"{_cases_brief(cases)}\n\n"
        "# 本轮自动化模式\n"
        f"{_MODE_HINTS.get(mode, _MODE_HINTS[MODE_LOCAL_PYTEST])}\n\n"
        + (f"# 服务访问地址\nBASE_URL 默认值：{base_url}\n\n" if base_url else "")
        + (f"{guidance}\n\n" if guidance.strip() else "")
        + "请输出 JSON（只含 test_generated.py 一个文件）。"
    )
    try:
        raw = await invoke_json(
            system_prompt=SYSTEM_PROMPT_SCRIPT,
            user_prompt=user_prompt,
            response_model=_ScriptBundle,
            response_type="test_script",
        )
    except Exception as e:  # noqa: BLE001 - 脚本生成失败不能打断主流程
        reason = f"脚本生成失败：{type(e).__name__}: {str(e)[:200]}"
        logger.warning("[test_script] %s", reason)
        return {"test_scripts": _skipped(mode, reason)}

    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    try:
        bundle = _ScriptBundle.model_validate(raw)
    except Exception as e:  # noqa: BLE001
        return {"test_scripts": _skipped(mode, f"脚本生成结果不合规：{str(e)[:200]}")}
    files, error = _validate_bundle(bundle, profile)
    if error:
        return {"test_scripts": _skipped(mode, error)}
    notes = [str(n)[:300] for n in (bundle.notes or []) if str(n).strip()]
    written = _write_bundle(project_root, files or [], profile, mode, guidance, notes)
    logger.info("[test_script] 已生成自动化脚本 → %s（%d 个文件）", written["dir"], len(written["files"]))
    return {"test_scripts": written}


def test_script_node(state: GlobalState) -> dict[str, Any]:
    """同步入口：按测试环境把用例翻译成可执行 pytest 套件。"""
    return asyncio.run(_generate_async(state))


__all__ = [
    "GENERATED_FILE", "SCRIPT_DIR", "make_test_script_node", "test_script_node",
    "_validate_bundle", "_write_bundle",
]


def make_test_script_node():
    """工厂形式（与 make_*_node 保持一致；本节点不依赖 Provider，直接走 LLM）。"""
    def node(state: GlobalState) -> dict[str, Any]:
        return test_script_node(state)
    node.__name__ = "test_script_node"
    node.async_version = _generate_async  # type: ignore[attr-defined]
    return node
