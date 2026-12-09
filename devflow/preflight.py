"""环境预检（preflight）：动测试之前，对测试环境档案做一遍确定性校验。

预检查的是「自动化要动手前必须成立的条件」，全部在本机确定性执行、不调 LLM：
  平台与连接  目标环境与 devflow 所在机器的关系（本机能代跑，还是只能产出脚本）
  自动化模式  按部署形态推出的测试方式，以及当前执行器能不能做
  工具链      声明必需 / 模式默认需要的工具是否就位（which + 版本）
  Python      测试解释器能不能起、装没装 pytest、它的标准输出编码是什么
  编码        项目文件的编码与行尾（抽样探测）；档案声明与探测是否一致
  变更范围    仓库 / 分支 / commit 范围能否解析，本次升级涉及哪些文件
  可达性      组件与数据库的地址端口通不通
  禁止事项    禁止的工具是否与执行配置冲突

边界要说清楚：预检跑在 devflow 所在机器上。目标是远程环境时，本机只能核对工具链
与可达性，目标机上的编码 / 工具如实标「未检查」，不冒充已确认。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import testenv
from .encoding import (
    CP936,
    GB18030,
    GBK,
    NEWLINE_CRLF,
    UNKNOWN,
    UTF8,
    UTF8_SIG,
    decode_best_effort,
    detect_bytes_encoding,
    encoding_label,
    host_encoding_info,
    is_gbk_family,
    normalize_encoding_name,
)
from .testenv import (
    MODE_LOCAL_PYTEST,
    MODE_MANUAL,
    MODE_SCRIPT,
    MODE_SERVICE_API,
    effective_encoding,
    effective_newline,
)

# ═══════════════════════════════════════════════════════════════════
# 工具目录
# ═══════════════════════════════════════════════════════════════════

# 命令名 → (中文名, 可执行文件别名按序, 版本参数, 缺失时的安装提示)
TOOL_CATALOG: dict[str, dict[str, Any]] = {
    "python": ("Python", ("python3", "python", "py"), ["--version"],
               "python.org 下载安装；测试默认用 devflow 自己的解释器"),
    "pip": ("pip", ("pip3", "pip"), ["--version"], "python -m ensurepip --upgrade"),
    "pytest": ("pytest", ("pytest",), ["--version"], "pip install pytest"),
    "uv": ("uv", ("uv",), ["--version"], "pip install uv（Python 包与环境管理，比 pip 快很多）"),
    "ruff": ("ruff", ("ruff",), ["--version"], "pip install ruff（Python 代码检查）"),
    "node": ("Node.js", ("node",), ["--version"], "nodejs.org 下载 LTS"),
    "npm": ("npm", ("npm",), ["--version"], "随 Node.js 安装"),
    "npx": ("npx", ("npx",), ["--version"], "随 Node.js 安装"),
    "go": ("Go", ("go",), ["version"], "go.dev 下载安装"),
    "git": ("Git", ("git",), ["--version"], "git-scm.com 下载安装"),
    "bash": ("bash", ("bash",), ["--version"],
             "Windows 用 Git for Windows 自带的 Git Bash（禁用 PowerShell 后的脚本壳）"),
    "rg": ("ripgrep", ("rg",), ["--version"],
           "brew / apt / scoop / cargo install ripgrep（比 grep 快得多的代码搜索）"),
    "fd": ("fd", ("fd", "fdfind"), ["--version"],
           "brew / apt / scoop / cargo install fd-find（比 find 好用的文件查找）"),
    "jq": ("jq", ("jq",), ["--version"], "brew / apt / scoop install jq（命令行处理 JSON）"),
    "curl": ("curl", ("curl",), ["--version"], "系统自带或 curl.se 下载"),
    "ssh": ("OpenSSH 客户端", ("ssh",), ["-V"], "系统自带或安装 openssh-client"),
    "docker": ("Docker", ("docker",), ["--version"], "Docker Desktop / docker engine"),
    "kubectl": ("kubectl", ("kubectl",), ["--version", "--client"], "kubernetes.io 下载"),
    "java": ("Java", ("java",), ["-version"], "JDK 8+"),
    "mvn": ("Maven", ("mvn",), ["--version"], "maven.apache.org 下载"),
    "gradle": ("Gradle", ("gradle",), ["--version"], "gradle.org 下载"),
    "mysql": ("MySQL 客户端", ("mysql",), ["--version"], "随 MySQL 安装或单独装 client"),
    "psql": ("PostgreSQL 客户端", ("psql",), ["--version"], "postgresql.org 下载"),
    "sqlcmd": ("SQL Server 客户端", ("sqlcmd",), ["-?"], "随 SQL Server 安装"),
    "sqlplus": ("Oracle 客户端", ("sqlplus",), ["-V"], "Oracle Instant Client"),
    "mongosh": ("MongoDB Shell", ("mongosh", "mongo"), ["--version"], "mongodb.com 下载"),
    "redis-cli": ("Redis 客户端", ("redis-cli",), ["--version"], "redis.io 下载"),
    "iconv": ("iconv", ("iconv",), ["--version"], "系统自带（编码转换，排查乱码用）"),
}

# 各自动化模式 / 平台下默认要就位的工具（用户在档案 toolchain 里声明的另算，且更严）
_RECOMMENDED_ALWAYS: tuple[str, ...] = ("git", "curl", "rg", "fd", "jq")

# 数据库类型 → 默认端口（档案里没写端口时用它探测）
_DB_DEFAULT_PORTS: dict[str, int] = {
    "mysql": 3306, "mariadb": 3306, "postgresql": 5432, "postgres": 5432,
    "oracle": 1521, "sqlserver": 1433, "mssql": 1433, "redis": 6379, "mongodb": 27017,
    "mongo": 27017,
}


def required_tools(
    mode: str, target_platform: str, *, has_repo: bool, access: str
) -> tuple[list[str], list[str]]:
    """→ (必需, 建议)。必需缺失 = 未通过；建议缺失 = 警告。"""
    # 「python 是否就位」由 check_python 直接探测测试解释器（含 pytest），
    # 不在这里按 PATH 找——PATH 上的 python3 常常不是跑测试的那个解释器
    required: list[str] = []
    recommended: list[str] = list(_RECOMMENDED_ALWAYS)
    if has_repo:
        required.append("git")
    if target_platform == "windows":
        recommended.append("bash")
    if access in ("ssh", "rdp"):
        recommended.append("ssh")
    return required, recommended


def find_tool(name: str) -> tuple[str | None, str]:
    """命令名 → (可执行文件路径或 None, 实际用的别名)。"""
    spec = TOOL_CATALOG.get(name)
    aliases = spec[1] if spec else (name,)
    for alias in aliases:
        found = shutil.which(alias)
        if found:
            return found, alias
    return None, aliases[0]


def tool_version(path: str, name: str, *, timeout: float = 5.0) -> str:
    """尽力取版本号（首行、截短）；取不到返回空串，绝不因为探测版本而失败。"""
    spec = TOOL_CATALOG.get(name)
    args = spec[2] if spec else ["--version"]
    rc, out, err = _run([path, *args], timeout=timeout)
    text = (out if out.strip() else err).strip().splitlines()
    return text[0][:60] if text and rc is not None else ""


def tool_hint(name: str) -> str:
    spec = TOOL_CATALOG.get(name)
    return spec[3] if spec else f"请安装 {name} 并加入 PATH"


def _run(
    cmd: list[str], *, cwd: str | None = None, timeout: float = 15.0,
    env: dict[str, str] | None = None,
) -> tuple[int | None, str, str]:
    """起子进程（不经 shell），返回 (退出码, stdout, stderr)；起不来 → (None, '', 原因)。"""
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, capture_output=True, timeout=timeout,
            env={**os.environ, **(env or {})} if env else None,
        )
    except FileNotFoundError as e:
        return None, "", f"未找到可执行文件: {e}"
    except subprocess.TimeoutExpired:
        return None, "", f"执行超时（>{timeout:g}s）"
    except OSError as e:
        return None, "", f"无法启动: {e}"
    return proc.returncode, decode_best_effort(proc.stdout), decode_best_effort(proc.stderr)


def _git(repo: Path, *args: str, timeout: float = 15.0) -> tuple[int | None, str]:
    """在仓库里跑一条 git 命令 → (退出码, stdout)。core.quotepath=false 让中文路径原样输出。

    stdout 不做 strip：git status --porcelain 每行以「XY 」状态位开头，首行的前导空格
    是状态位的一部分，strip 掉会把文件名切掉第一个字母。
    """
    rc, out, _ = _run(
        ["git", "-C", str(repo), "-c", "core.quotepath=false", *args], timeout=timeout
    )
    return rc, out


# ═══════════════════════════════════════════════════════════════════
# 检查结果结构
# ═══════════════════════════════════════════════════════════════════


def _check(
    check_id: str, label: str, status: str, detail: str, *, hint: str = ""
) -> dict[str, Any]:
    """一条检查结果。status：ok / warn / fail / skip / unknown（未检查）。"""
    return {"id": check_id, "label": label, "status": status, "detail": detail, "hint": hint}


def _clip(text: str, limit: int = 300) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ═══════════════════════════════════════════════════════════════════
# 项目文件编码抽样
# ═══════════════════════════════════════════════════════════════════

_TEXT_T1 = {
    ".py", ".java", ".xml", ".properties", ".sql", ".bat", ".cmd", ".ps1", ".sh",
    ".ini", ".cfg", ".conf", ".yaml", ".yml", ".json", ".toml",
}
_TEXT_T2 = {
    ".c", ".h", ".cpp", ".hpp", ".cs", ".vb", ".js", ".ts", ".tsx", ".jsx", ".html",
    ".htm", ".css", ".jsp", ".php", ".go", ".rs", ".vue", ".txt", ".md", ".gradle", ".csv",
}
_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
    "target", ".devflow_backup", ".idea", ".vscode", ".tox", ".mypy_cache", ".pytest_cache",
    "site-packages", ".gradle", "obj", ".ruff_cache", "egg-info",
}
_TEXT_ENCODINGS = (UTF8, UTF8_SIG, GBK, CP936, GB18030)


def survey_encodings(
    root: str | Path | None, *, max_files: int = 300, max_bytes: int = 512 * 1024
) -> dict[str, Any]:
    """抽样探测项目里的文本文件 → 编码分布、占多数的编码与行尾。

    优先看源码 / 配置（第一梯队），按目录深度由浅入深，最多 max_files 个；
    单文件超过 max_bytes 的跳过（不截半截字节，避免把多字节字符切坏）。
    """
    out: dict[str, Any] = {
        "scanned": 0, "encoding": None, "newline": None,
        "by_encoding": {}, "examples": {}, "undecodable": [], "newlines": {},
    }
    base = Path(root) if root else None
    if base is None or not base.is_dir():
        return out
    candidates: list[tuple[int, int, str]] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for fn in filenames:
            ext = os.path.splitext(fn)[1].lower()
            tier = 1 if ext in _TEXT_T1 else 2 if ext in _TEXT_T2 else 0
            if not tier:
                continue
            p = Path(dirpath) / fn
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if not size or size > max_bytes:
                continue
            rel = p.relative_to(base)
            candidates.append((tier, len(rel.parts), str(p)))
    candidates.sort()

    tally: Counter = Counter()
    examples: dict[str, list[str]] = {}
    eols: Counter = Counter()
    undecodable: list[str] = []
    for _, _, path in candidates[:max_files]:
        try:
            data = Path(path).read_bytes()
        except OSError:
            continue
        info = detect_bytes_encoding(data)
        key = info.encoding if info.stable else "unstable"
        tally[key] += 1
        rel = os.path.relpath(path, base)
        if key in (UNKNOWN, "unstable"):
            undecodable.append(rel)
        examples.setdefault(key, [])
        if len(examples[key]) < 5:
            examples[key].append(rel)
        crlf = data.count(b"\r\n")
        lone = data.count(b"\n") - crlf
        if crlf or lone:
            eols[NEWLINE_CRLF if crlf > lone else "lf"] += 1

    out["scanned"] = sum(tally.values())
    out["by_encoding"] = dict(tally)
    out["examples"] = examples
    out["undecodable"] = undecodable[:20]
    out["newlines"] = dict(eols)
    out["newline"] = (
        eols.most_common(1)[0][0] if eols and len(eols) == 1
        else ("mixed" if len(eols) > 1 else None)
    )
    non_ascii = {k: v for k, v in tally.items() if k in _TEXT_ENCODINGS}
    families = {"gbk" if is_gbk_family(k) else "utf8" for k in non_ascii}
    if not non_ascii:
        # 一个可判定的非 ASCII 文件都没有：有纯 ASCII 文件就是 ascii，
        # 只有不可判定的文件则是 None（不能冒充纯 ASCII）
        out["encoding"] = "ascii" if tally.get("ascii") else None
    elif len(families) > 1:
        out["encoding"] = "mixed"
    elif families == {"gbk"}:
        # 报最眼熟的名字；CP936 / GB18030 只有在项目里真出现时才这么报
        out["encoding"] = GBK if GBK in non_ascii else max(non_ascii, key=non_ascii.get)
    else:
        out["encoding"] = UTF8_SIG if set(non_ascii) == {UTF8_SIG} else UTF8
    return out


# ═══════════════════════════════════════════════════════════════════
# 各项检查
# ═══════════════════════════════════════════════════════════════════


def check_platform(
    profile: dict[str, Any], host: dict[str, Any], *, has_code: bool = True
) -> dict[str, Any]:
    """目标环境与 devflow 所在机器的关系。

    has_code=False（仅需求模式，用例由人工执行）时 devflow 在哪台机器上无关紧要，
    只把目标环境如实列出来；有代码要本机执行时才比对平台、提示矛盾。
    """
    target = str(profile.get("platform") or "").strip()
    access = str(profile.get("access") or "").strip()
    host_id = testenv.local_platform_id()
    host_name = {"windows": "Windows", "linux": "Linux", "macOS": "macOS"}.get(host_id, host["system"])
    if not target or target == "unknown":
        return _check("platform.target", "目标平台", "warn",
                      "目标平台未确认：编码、行尾、可用工具都取决于它", hint="在档案里选测试环境的操作系统")
    if not has_code:
        return _check(
            "platform.target", "平台与连接", "ok",
            f"目标环境：{testenv.choice_label('platform', target)}"
            + (f" · {testenv.choice_label('access', access)}" if access else "")
            + "（未提供项目代码，用例由人工在该环境执行）",
        )
    if access and access != "local":
        return _check(
            "platform.target", "平台与连接", "warn",
            f"目标环境在远端（{testenv.choice_label('platform', target)} · "
            f"{testenv.choice_label('access', access)}）：本机预检只覆盖工具链与可达性，"
            "目标机上的编码与工具需另行确认",
        )
    if target != host_id:
        target_txt = testenv.choice_label("platform", target)
        if not access:
            # 连接方式没选：目标平台和本机不一致，大概率是远程——提醒确认，不武断判「未通过」
            return _check(
                "platform.target", "平台与连接", "warn",
                f"目标平台是 {target_txt}，devflow 运行在 {host_name}：测试大概率要在目标机执行，"
                "但连接方式未确认",
                hint="在档案「连接方式」里选 ssh / rdp 等；确实在本机跑请把目标平台改成当前系统",
            )
        return _check(
            "platform.target", "平台与连接", "fail",
            f"档案标注为本机执行，但目标平台写的是 {target_txt}，"
            f"而 devflow 运行在 {host_name}：两者矛盾",
            hint="测试在别的机器上请把连接方式改成 ssh / rdp 等",
        )
    acp = host.get("ansi_code_page")
    cp_txt = f"，系统代码页 {acp}" if acp else ""
    return _check(
        "platform.target", "平台与连接", "ok",
        f"本机执行：devflow 与被测系统在同一台机器（{host_name}{cp_txt}）",
    )


def check_mode(profile: dict[str, Any], *, has_code: bool, stack: list[str]) -> tuple[dict[str, Any], str]:
    """自动化模式 + 当前执行器能否胜任。"""
    mode = testenv.derive_automation_mode(profile, has_code=has_code, stack=stack)
    spec = testenv.AUTOMATION_MODES[mode]
    executable, why = testenv.mode_executability(mode, profile)
    if mode == MODE_MANUAL:
        return _check("mode.automation", "自动化模式", "skip", f"{spec['label']}：{spec['summary']}"), mode
    status, detail = ("ok", f"{spec['label']}——{why}") if executable else (
        "warn", f"{spec['label']}——{spec['summary']}；{why}（本轮不自动执行，只产出用例 / 脚本）"
    )
    return _check("mode.automation", "自动化模式", status, detail), mode


def check_python(
    profile: dict[str, Any], *, env_vars: dict[str, str] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """测试解释器：能不能起、有没有 pytest、标准输出编码是什么（测试日志按它解码）。"""
    exe = str(profile.get("python_exe") or "").strip() or sys.executable
    probe: dict[str, Any] = {"exe": exe, "version": None, "pytest": None,
                             "stdout_encoding": None, "utf8_mode": None, "error": None}
    hit = testenv.guard_command([exe], profile)
    if hit:
        probe["error"] = f"解释器 {exe} 是档案里禁止调用的工具（{hit}）"
        return _check("python.interpreter", "测试解释器", "fail", probe["error"]), probe
    rc, out, err = _run([exe, "-c", _PY_PROBE], timeout=30, env=env_vars)
    if rc != 0 or not out.strip():
        probe["error"] = f"无法启动 Python 解释器 {exe}：{_clip((err or out).strip() or '无输出', 200)}"
        return _check("python.interpreter", "测试解释器", "fail", probe["error"],
                      hint="在档案里填目标项目虚拟环境的 python.exe 路径"), probe
    try:
        info = json.loads(out.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        info = {}
    probe.update({
        "version": info.get("version"), "pytest": info.get("pytest"),
        "stdout_encoding": normalize_encoding_name(info.get("stdout_encoding")) or info.get("stdout_encoding"),
        "utf8_mode": info.get("utf8_mode"),
    })
    if not probe["pytest"]:
        return _check(
            "python.interpreter", "测试解释器", "fail",
            f"{exe}（Python {probe['version']}）未安装 pytest，测试无法执行",
            hint=f"{exe} -m pip install pytest",
        ), probe
    out_enc = probe["stdout_encoding"] or ""
    enc_txt = encoding_label(out_enc) + ("（中文 Windows 代码页，测试日志按它解码）" if is_gbk_family(out_enc) else "")
    return _check(
        "python.interpreter", "测试解释器", "ok",
        f"{exe} · Python {probe['version']} · pytest {probe['pytest']} · 标准输出编码 {enc_txt}",
    ), probe


_PY_PROBE = (
    "import json, sys\n"
    "out = {'version': sys.version.split()[0],"
    " 'stdout_encoding': (sys.stdout.encoding or '').lower(),"
    " 'utf8_mode': int(sys.flags.utf8_mode)}\n"
    "try:\n"
    "    import pytest\n"
    "    out['pytest'] = getattr(pytest, '__version__', '?')\n"
    "except Exception:\n"
    "    out['pytest'] = None\n"
    "print(json.dumps(out))\n"
)


def check_tools(
    profile: dict[str, Any], mode: str, *, has_repo: bool, with_versions: bool = True
) -> list[dict[str, Any]]:
    """工具链：声明必需的逐个确认；模式默认需要的必需；常用工具只给建议。"""
    target = str(profile.get("platform") or "").strip()
    access = str(profile.get("access") or "").strip()
    required_default, recommended = required_tools(
        mode, target, has_repo=has_repo, access=access
    )
    declared = [str(t).strip() for t in (profile.get("toolchain") or []) if str(t).strip()]
    checks: list[dict[str, Any]] = []
    seen: set[str] = set()

    def one(name: str, *, mandatory: bool, why: str) -> dict[str, Any]:
        seen.add(name)
        path, alias = find_tool(name)
        if path is None:
            return _check(
                f"tool.{name}", f"工具 · {TOOL_CATALOG.get(name, (name,))[0]}", "fail" if mandatory else "warn",
                f"未找到 {alias}（{why}）", hint=tool_hint(name),
            )
        version = tool_version(path, name) if with_versions else ""
        return _check(
            f"tool.{name}", f"工具 · {TOOL_CATALOG.get(name, (name,))[0]}", "ok",
            f"{path}" + (f" · {version}" if version else ""),
        )

    for name in declared:
        checks.append(one(_tool_key(name), mandatory=True, why="档案声明为测试必需"))
    for name in required_default:
        if name not in seen:
            checks.append(one(name, mandatory=True, why="当前自动化模式需要"))
    for name in recommended:
        if name not in seen:
            checks.append(one(name, mandatory=False, why="常用工具，缺失时相应能力不可用"))
    return checks


def _tool_key(name: str) -> str:
    return name.strip().lower().replace(".exe", "")


def check_encoding(
    profile: dict[str, Any], survey: dict[str, Any], *, remote: bool
) -> list[dict[str, Any]]:
    """编码：项目文件探测结果 vs 档案声明；GBK 环境把落盘口径讲明白。"""
    checks: list[dict[str, Any]] = []
    declared = str(profile.get("encoding") or "").strip()
    enc, source = effective_encoding(profile, {"project": survey})
    nl, _ = effective_newline(profile, {"project": survey})
    eol_txt = {"crlf": "CRLF", "lf": "LF"}.get(nl, nl)
    found = survey.get("encoding")

    def _effect() -> str:
        origin = {"declared": "档案声明", "detected": "按项目文件探测", "default": "默认"}.get(source, source)
        return f"新文件按 {encoding_label(enc)}（{origin}）、行尾 {eol_txt} 写入；已有文件一律沿用自身编码"

    if not survey.get("scanned"):
        checks.append(_check(
            "encoding.project", "项目文件编码", "skip",
            f"项目里没有可探测的文本文件；{_effect()}",
        ))
    elif found == "mixed":
        by = survey.get("by_encoding") or {}
        detail = "项目里 GBK 与 UTF-8 文件并存（" + "、".join(
            f"{encoding_label(k)} {v} 个" for k, v in sorted(by.items()) if k in _TEXT_ENCODINGS
        ) + f"）；{_effect()}——请确认新文件该用哪种编码"
        checks.append(_check("encoding.project", "项目文件编码", "warn", detail,
                             hint="在档案「文件编码」里明确选择"))
    elif found in _TEXT_ENCODINGS:
        status, detail, hint = "ok", f"项目文件编码：{encoding_label(found)}（抽样 {survey['scanned']} 个文件）；{_effect()}", ""
        if declared and declared != testenv.ENCODING_AUTO and not _same_family(declared, found):
            status, detail = "warn", (
                f"档案声明 {encoding_label(declared)}，但项目文件探测为 {encoding_label(found)}"
                f"（抽样 {survey['scanned']} 个）；{_effect()}"
            )
        elif declared == testenv.ENCODING_AUTO or not declared:
            hint = "建议在档案里明确选定，避免换机器 / 换人后口径漂移"
        if is_gbk_family(found) or is_gbk_family(enc):
            detail += "。GBK 环境：脚本修改保持原编码，禁止另存为 UTF-8"
        checks.append(_check("encoding.project", "项目文件编码", status, detail, hint=hint))
    else:  # ascii / None
        checks.append(_check(
            "encoding.project", "项目文件编码", "ok",
            f"项目文本文件目前是纯 ASCII（抽样 {survey['scanned']} 个）；{_effect()}",
        ))
    if survey.get("undecodable"):
        bad = survey["undecodable"]
        more = f" 等 {len(bad)} 个" if len(bad) > 3 else ""
        checks.append(_check(
            "encoding.undecodable", "无法判定编码的文件", "warn",
            f"{('、'.join(bad[:3]))}{more}文件的编码无法安全判定，devflow 不会自动改写它们",
        ))
    if survey.get("newline") == "mixed":
        checks.append(_check(
            "encoding.newline", "行尾", "warn",
            "项目里 CRLF 与 LF 并存：改动保持每个文件原有的行尾，新文件按 " + eol_txt,
        ))
    if remote:
        checks.append(_check(
            "encoding.target", "目标机编码", UNKNOWN,
            "目标环境在远端：目标机的代码页 / 文件编码无法从本机确认，请人工确认后在档案里注明",
        ))
    return checks


def _same_family(a: str, b: str) -> bool:
    na, nb = normalize_encoding_name(a), normalize_encoding_name(b)
    if na in (UTF8, UTF8_SIG) and nb in (UTF8, UTF8_SIG):
        return True
    return na is not None and nb is not None and is_gbk_family(na) and is_gbk_family(nb)


def check_scope(
    scope: dict[str, Any], project_root: str, *, has_git: bool, seeded: tuple[str, ...] | list[str] = ()
) -> tuple[dict[str, Any], dict[str, Any]]:
    """变更范围：仓库 / 分支 / commit 范围能否解析，本次升级涉及哪些文件。

    seeded：档案里由机器自动填充的字段（testenv.AUTO_KEY）。自动填的仓库就是项目根、
    不是用户声明的范围——解析不了记 skip（提示），不算未通过；用户自己写的才算。
    """
    declared = bool(str(scope.get("base_ref") or "").strip()) or (
        bool(str(scope.get("repo") or "").strip()) and "change_scope.repo" not in set(seeded)
    )
    repo = str(scope.get("repo") or "").strip() or str(project_root or "").strip()
    detected: dict[str, Any] = {
        "repo": repo, "branch": "", "head": "", "base": "", "changed_files": [],
        "changed_count": 0, "dirty_count": 0, "note": "",
    }

    def done(status: str, detail: str, hint: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
        return _check("scope.git", "变更范围", status, detail, hint=hint), detected

    if not repo:
        return done("skip", "未提供仓库，无法圈定本次涉及的代码")
    if not has_git:
        return done("skip" if not declared else "fail", "未安装 git，无法解析变更范围", "请先安装 Git")
    if not Path(repo).is_dir():
        return done("fail" if declared else "skip", f"仓库目录不存在：{repo}")
    rc, out = _git(repo, "rev-parse", "--is-inside-work-tree")
    if rc != 0 or out.strip() != "true":
        return done("fail" if declared else "skip", f"{repo} 不是 git 仓库，无法按 commit 圈定变更范围")

    _, branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    rc_head, head = _git(repo, "rev-parse", "--short", "HEAD")
    detected["branch"] = branch.strip()
    detected["head"] = head.strip() if rc_head == 0 else ""
    _, status = _git(repo, "status", "--porcelain")
    dirty = [ln[3:].split(" -> ")[-1].strip() for ln in status.splitlines() if len(ln) > 3]
    detected["dirty_count"] = len(dirty)

    base = str(scope.get("base_ref") or "").strip()
    head_ref = str(scope.get("head_ref") or "").strip() or "HEAD"
    paths = [str(p) for p in (scope.get("paths") or []) if str(p).strip()]
    where = f"{repo} @ {detected['branch'] or '（无提交）'}"
    if base:
        shas: dict[str, str] = {}
        for label, ref in (("base", base), ("head", head_ref)):
            rc, sha = _git(repo, "rev-parse", "--verify", "--short", f"{ref}^{{commit}}")
            if rc != 0:
                return done("fail", f"{where}：无法解析 {label}「{ref}」（不是有效的 commit / tag / 分支）",
                            "git log --oneline 看一眼可用的提交号")
            shas[label] = sha.strip()
        _, diff = _git(repo, "diff", "--name-status", base, head_ref, *(["--", *paths] if paths else []))
        changed = [ln.split("\t")[-1].strip() for ln in diff.splitlines() if ln.strip()]
        detected.update({"base": shas["base"], "head": shas["head"],
                         "changed_files": changed[:300], "changed_count": len(changed)})
        dirty_txt = f"；工作区另有 {len(dirty)} 个未提交改动未计入" if dirty else ""
        detail = f"{where}：{shas['base']}..{shas['head']} 共 {len(changed)} 个文件{dirty_txt}"
        if not changed:
            return done("warn", detail + "——范围内没有改动，基线选对了吗？")
        return done("ok", detail)
    if dirty:
        detected["changed_files"], detected["changed_count"] = dirty[:300], len(dirty)
        detected["note"] = f"未指定基线：按工作区未提交的 {len(dirty)} 个文件作为本次变更范围"
        return done("ok", f"{where}：HEAD {detected['head'] or '（无提交）'}；{detected['note']}",
                    "要精确圈定本次升级的代码，在档案里填「基线」commit / tag")
    detected["note"] = "未指定基线，工作区也没有未提交改动"
    return done("warn", f"{where}：HEAD {detected['head'] or '（无提交）'}；{detected['note']}",
                "在档案里填「基线」（commit / tag / 分支），圈出本次升级涉及的代码")


# ── 可达性 ──────────────────────────────────────────────────


def tcp_reachable(host: str, port: int, *, timeout: float = 1.5) -> tuple[bool, str]:
    """TCP 连一下（只连不发数据，不依赖任何客户端）。"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, ""
    except (OSError, ValueError) as e:
        return False, type(e).__name__ if isinstance(e, socket.timeout) else str(e)[:80]


def http_reachable(url: str, *, timeout: float = 3.0) -> tuple[bool, str]:
    """对健康检查地址发一个 GET（状态码 < 500 即认为服务在）。"""
    try:
        import httpx

        resp = httpx.get(url, timeout=timeout, follow_redirects=False)
        return resp.status_code < 500, f"HTTP {resp.status_code}"
    except ImportError:
        import urllib.error
        import urllib.request

        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - 用户给的测试地址
                return True, f"HTTP {resp.status}"
        except urllib.error.HTTPError as e:
            return True, f"HTTP {e.code}"
        except (urllib.error.URLError, OSError, ValueError) as e:
            return False, str(getattr(e, "reason", e))[:80]
    except Exception as e:  # noqa: BLE001 - 连接类错误统一成不可达
        return False, type(e).__name__


def _url_host_port(url: str) -> tuple[str, int] | None:
    try:
        parsed = urlparse(url if "://" in url else f"http://{url}")
        host = parsed.hostname or ""
        if not host:
            return None
        return host, parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None


def check_reachability(
    profile: dict[str, Any], *, timeout: float = 1.5, max_targets: int = 8
) -> list[dict[str, Any]]:
    """组件与数据库的地址端口通不通（TCP；声明了健康检查地址的再发一个 GET）。

    连不上只记警告：服务没起、网络不通时用例照样能产出，但接口类用例执行不了——
    这是需要人知道的事，不是流程该停下来的事。
    """
    targets: list[dict[str, Any]] = []

    def add(name: str, host: str, port: int, health: str = "") -> None:
        # 同一地址只探一次；健康检查地址并入已有条目（base_url 与 health_url 同主机端口很常见）
        for t in targets:
            if t["name"] == name and t["host"] == host and t["port"] == port:
                if health:
                    t["health"] = health
                return
        targets.append({"name": name, "host": host, "port": port, "health": health})

    for comp in profile.get("components") or []:
        if not isinstance(comp, dict):
            continue
        name = str(comp.get("name") or "组件")
        health = str(comp.get("health_url") or "").strip()
        for key in ("base_url", "health_url"):
            hp = _url_host_port(str(comp.get(key) or "").strip())
            if hp:
                add(name, hp[0], hp[1], health if key == "health_url" else "")
        if comp.get("host") and comp.get("port"):
            add(name, str(comp["host"]), int(comp["port"]))
    for db in profile.get("databases") or []:
        if not isinstance(db, dict) or not str(db.get("host") or "").strip():
            continue
        kind = str(db.get("kind") or "").strip().lower()
        port = db.get("port") or _DB_DEFAULT_PORTS.get(kind)
        if port:
            add(str(db.get("name") or kind or "数据库"), str(db["host"]).strip(), int(port))

    if not targets:
        return []
    checks: list[dict[str, Any]] = []
    for t in targets[:max_targets]:
        label = f"{t['name']}（{t['host']}:{t['port']}）"
        ok, why = tcp_reachable(t["host"], t["port"], timeout=timeout)
        if not ok:
            checks.append(_check(
                f"reach.{t['name']}", "可达性", "warn",
                f"{label} 连接失败（{why or '超时'}）：服务没起或网络不通时不影响产出用例，"
                "但接口类用例无法执行",
            ))
            continue
        detail = f"{label} 可连接"
        if t["health"]:
            h_ok, h_why = http_reachable(t["health"], timeout=max(timeout, 3.0))
            detail += f"；健康检查 {t['health']} → {h_why}"
            ok = h_ok
        checks.append(_check(f"reach.{t['name']}", "可达性", "ok" if ok else "warn", detail))
    if len(targets) > max_targets:
        checks.append(_check(
            "reach.more", "可达性", "skip",
            f"另有 {len(targets) - max_targets} 个地址未探测（上限 {max_targets}）",
        ))
    return checks


def check_prohibitions(profile: dict[str, Any], mode: str) -> list[dict[str, Any]]:
    """禁止事项：与执行配置有没有冲突；Windows 上给出禁用 PowerShell 的提醒。"""
    checks: list[dict[str, Any]] = []
    banned = testenv.banned_tools(profile)
    conflicts: list[str] = []
    for name in (profile.get("toolchain") or []):
        key = _tool_key(str(name))
        if key in banned:
            conflicts.append(str(name))
    if str(profile.get("python_exe") or "").strip() and testenv.guard_command(
        [str(profile["python_exe"])], profile
    ):
        conflicts.append("python_exe")
    if conflicts:
        checks.append(_check(
            "ban.conflict", "禁止事项", "fail",
            f"这些工具同时被列为「测试所需」和「禁止调用」：{'、'.join(conflicts)}",
            hint="二者只能留一个",
        ))
    if banned:
        checks.append(_check(
            "ban.tools", "禁止调用的工具", "ok",
            f"将拦截：{'、'.join(banned)}——devflow 启动的命令先过守卫；agent 后端以硬约束写进指令",
        ))
    has_text = any(
        "powershell" in str(p).lower() or "pwsh" in str(p).lower() for p in (profile.get("prohibitions") or [])
    )
    if str(profile.get("platform") or "") == "windows" and not has_text and "powershell" not in banned:
        checks.append(_check(
            "ban.convention", "平台惯例", "ok",
            "Windows 环境的常见约束是禁用 PowerShell（执行策略 / 交互易卡死）：需要的话在下方建议里一键采纳",
        ))
    return checks


# ═══════════════════════════════════════════════════════════════════
# 汇总
# ═══════════════════════════════════════════════════════════════════


def run_preflight(
    profile: dict[str, Any] | None,
    requirement: dict[str, Any] | None,
    *,
    with_versions: bool = True,
    reach_timeout: float = 1.5,
) -> dict[str, Any]:
    """对档案跑一遍完整预检，返回报告（门禁载荷 / 指导注入 / 缓存共用）。

    报告可由 (档案, requirement) 完全重算；fingerprint 是这对输入的指纹，
    调用方据此判断缓存的报告还作不作数。
    """
    from .schemas import has_project_code

    prof = testenv.normalize_profile(profile)
    req = requirement or {}
    has_code = has_project_code(req)
    root = str(req.get("project_root") or "").strip()
    host = host_encoding_info()
    stack = testenv.detect_stack(root) if root else []
    remote = testenv.is_remote(prof)
    mode = testenv.derive_automation_mode(prof, has_code=has_code, stack=stack)
    git_path, _ = find_tool("git")

    checks: list[dict[str, Any]] = []
    checks.append(check_platform(prof, host, has_code=has_code))
    mode_check, mode = check_mode(prof, has_code=has_code, stack=stack)
    checks.append(mode_check)
    env_vars = prof.get("env_vars") or {}
    if mode in (MODE_LOCAL_PYTEST, MODE_SCRIPT, MODE_SERVICE_API):
        py_check, py_probe = check_python(prof, env_vars=env_vars or None)
        checks.append(py_check)
    else:
        py_probe = {"exe": prof.get("python_exe") or sys.executable, "version": None,
                    "pytest": None, "stdout_encoding": None, "error": None}
    checks += check_tools(
        prof, mode, has_repo=bool(root or prof.get("change_scope")), with_versions=with_versions
    )
    survey = survey_encodings(root) if root else {}
    checks += check_encoding(prof, survey, remote=remote)
    scope_check, scope = check_scope(
        prof.get("change_scope") or {}, root, has_git=git_path is not None,
        seeded=prof.get(testenv.AUTO_KEY) or (),
    )
    checks.append(scope_check)
    checks += check_reachability(prof, timeout=reach_timeout)
    checks += check_prohibitions(prof, mode)

    counts = {s: sum(1 for c in checks if c["status"] == s) for s in ("ok", "warn", "fail", "skip", UNKNOWN)}
    survey_ref = {"project": survey}
    enc, enc_source = effective_encoding(prof, survey_ref)
    newline, _ = effective_newline(prof, survey_ref)
    report: dict[str, Any] = {
        "schema": 1,
        "ran": True,
        "ok": counts["fail"] == 0,
        "counts": counts,
        "checks": checks,
        "mode": {"id": mode, "label": testenv.AUTOMATION_MODES[mode]["label"],
                 "executable": testenv.mode_executability(mode, prof)[0]},
        "encoding": {"effective": enc, "source": enc_source, "label": encoding_label(enc)},
        "newline": newline,
        "detected": {
            "host": host, "stack": stack, "scope": scope, "python": py_probe,
            "project": survey,
        },
        "seeded": list(prof.get(testenv.AUTO_KEY) or []),
        "suggestions": testenv.suggested_prohibitions(prof),
        "fingerprint": testenv.profile_fingerprint(prof, req),
        "ran_at": time.time(),
    }
    report["summary"] = testenv.gate_summary(report)
    return report


__all__ = [
    "TOOL_CATALOG", "check_encoding", "check_mode", "check_platform", "check_prohibitions",
    "check_python", "check_reachability", "check_scope", "check_tools", "find_tool",
    "http_reachable", "required_tools", "run_preflight", "survey_encodings", "tcp_reachable",
    "tool_hint", "tool_version",
]
