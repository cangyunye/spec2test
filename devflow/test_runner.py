"""本地测试执行器（执行闭环第二步：对落盘后的目标项目跑真实 pytest）。

职责：
  1. 在 project_root 里起子进程跑 `python -m pytest --junitxml=...`（不依赖目标项目装 devflow）
  2. 解析 junit-xml 回填结构化结果（passed/failed/errors/skipped/时长/失败明细）
  3. 超时杀进程；pytest 缺失 / 用法错误 → executed=False 并带原因（节点据此走 skip 而不是误判失败）

为什么不解析 stdout：junit-xml 是机器可读契约，失败用例的 message/system-out 稳定可提取；
stdout 只截尾留作 logs 供人工排查。

编码：pytest 的 stdout 按「该解释器在管道下的实际编码」解码——中文 Windows 上是代码页 936，
按 UTF-8 硬解会把中文失败信息变成乱码，还会被当作失败摘要喂回给模型。编码不靠猜：
先用同一个解释器 + 同一组环境变量问出 sys.stdout.encoding。

安全：只用 create_subprocess_exec 直接起进程、不经 shell；解释器命中测试环境档案的
禁止工具（如 powershell）时直接拒绝执行。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .encoding import decode_bytes, normalize_encoding_name

# 日志尾部保留字符数（防大项目 stdout 撑爆 state / checkpoint）
_LOG_TAIL_CHARS = 4000
# 单条失败信息保留字符数
_FAILURE_MSG_CHARS = 800


_STDOUT_ENCODING_PROBE = "import sys; print(sys.stdout.encoding or '')"


async def _probe_stdout_encoding(
    python_exe: str, *, cwd: str, env: dict[str, str] | None, timeout_sec: float = 20.0
) -> str | None:
    """问出测试解释器在管道下的 sys.stdout.encoding（与正式运行同一 cwd / 环境变量）。

    这就是 pytest 子进程写中文时用的编码：Windows 简体中文通常是 cp936，
    Python 3.15+ 开了 UTF-8 模式则是 utf-8——不问一下没法知道。
    注意只传解释器本身：带上 -m pytest 的话 -c 会被 pytest 当成配置文件参数。
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            python_exe, "-c", _STDOUT_ENCODING_PROBE,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except (OSError, asyncio.TimeoutError):
        return None
    if proc.returncode != 0:
        return None
    return normalize_encoding_name(out.decode("utf-8", errors="replace").strip())


async def run_pytest(
    project_root: str | Path,
    *,
    paths: list[str] | None = None,
    timeout_sec: int = 300,
    extra_args: list[str] | None = None,
    python_exe: str | None = None,
    env_vars: dict[str, str] | None = None,
    output_encoding: str | None = None,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在 project_root 执行 pytest，返回统一结构：
    {executed, passed, failed, errors, skipped, total, duration_sec,
     logs, failures: [{id, message}], error, output_encoding}

    executed=False 时 error 说明原因（pytest 缺失 / 超时 / 无法运行 / 被禁止事项拦截）。
    env_vars：注入测试进程的环境变量；output_encoding：留空自动探测。
    """
    from .testenv import guard_command

    root = Path(project_root)
    report: dict[str, Any] = {
        "executed": False,
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "total": 0,
        "duration_sec": 0.0,
        "logs": "",
        "failures": [],
        "error": None,
        "output_encoding": None,
    }
    if not root.is_dir():
        report["error"] = f"project_root 不存在: {root}"
        return report

    cmd_base = [python_exe or sys.executable, "-m", "pytest"]
    hit = guard_command([cmd_base[0]], profile)
    if hit:
        report["error"] = (
            f"测试解释器 {cmd_base[0]} 是测试环境档案里禁止调用的工具（{hit}），已拒绝执行"
        )
        return report
    env = {**os.environ, **(env_vars or {})} if env_vars else None

    with tempfile.TemporaryDirectory(prefix="devflow-pytest-") as td:
        junit = Path(td) / "junit.xml"
        cmd = [
            *cmd_base,
            "-p", "no:cacheprovider",
            "-q",
            f"--junitxml={junit}",
        ]
        if paths:
            cmd.extend(paths)
        if extra_args:
            cmd.extend(extra_args)

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(root),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
            )
        except OSError as e:
            report["error"] = f"无法启动 pytest 子进程: {e}"
            return report

        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except asyncio.TimeoutError:
            proc.kill()
            try:
                await proc.communicate()
            except Exception:
                pass
            report["error"] = f"pytest 执行超时（>{timeout_sec}s），已终止"
            report["logs"] = "[timeout]"
            return report

        enc: str | None = None
        if output_encoding:
            enc = normalize_encoding_name(output_encoding)
        else:
            try:  # 探测只是锦上添花：任何异常都不能打断测试执行
                enc = await _probe_stdout_encoding(cmd_base[0], cwd=str(root), env=env)
            except Exception:  # noqa: BLE001
                enc = None
        enc = enc or "utf-8"
        try:
            logs = decode_bytes(out or b"", enc)
        except UnicodeDecodeError:
            # 解释器声称的编码与实际输出对不上（被测程序直接写了别的编码的字节）：兜底替换
            logs = (out or b"").decode("utf-8", errors="replace")
        report["logs"] = logs[-_LOG_TAIL_CHARS:]
        report["output_encoding"] = enc

        # pytest 退出码：0 全过 / 1 有失败 / 5 没收集到用例；4=用法错误（如 pytest 未装）
        rc = proc.returncode
        if rc == 4:
            report["error"] = "pytest 不可用（用法错误，通常为目标环境未安装 pytest）"
            return report

        if not junit.is_file():
            report["error"] = f"pytest 未产出 junit 报告（退出码 {rc}）"
            return report

        try:
            _merge_junit(report, junit)
        except ET.ParseError as e:
            report["error"] = f"junit-xml 解析失败: {e}"
            return report

        report["executed"] = True
        report["total"] = (
            report["passed"] + report["failed"] + report["errors"] + report["skipped"]
        )
        if rc == 5 and report["total"] == 0:
            report["logs"] = (report["logs"] + "\n[devflow] 未收集到任何测试用例").strip()

    return report


def _merge_junit(report: dict[str, Any], junit: Path) -> None:
    """把 junit-xml 的统计与失败明细并进 report。兼容 <testsuite> 与 <testsuites> 根。"""
    tree = ET.parse(junit)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if not suites:
        raise ET.ParseError("no <testsuite> element")

    for suite in suites:
        report["passed"] += int(float(suite.get("tests", 0))) - int(
            float(suite.get("failures", 0))
        ) - int(float(suite.get("errors", 0))) - int(float(suite.get("skipped", 0)))
        report["failed"] += int(float(suite.get("failures", 0)))
        report["errors"] += int(float(suite.get("errors", 0)))
        report["skipped"] += int(float(suite.get("skipped", 0)))
        try:
            report["duration_sec"] += round(float(suite.get("time", 0)), 3)
        except ValueError:
            pass

        for case in suite.iter("testcase"):
            node = case.find("failure") if case.find("failure") is not None else case.find("error")
            if node is None:
                continue
            cid = _case_id(case)
            msg = (node.get("message") or (node.text or "")).strip()
            report["failures"].append(
                {"id": cid, "message": msg[:_FAILURE_MSG_CHARS]}
            )
    report["duration_sec"] = round(report["duration_sec"], 3)


def _case_id(case: ET.Element) -> str:
    file_attr = case.get("file")
    name = case.get("name", "?")
    if file_attr:
        return f"{file_attr}::{name}"
    cls = case.get("classname")
    return f"{cls}::{name}" if cls else name
