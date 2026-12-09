"""test_runner 单元测试：真实子进程跑 pytest + junit 解析。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from devflow.test_runner import run_pytest


def _make_project(tmp_path: Path, test_body: str) -> Path:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_it.py").write_text(test_body, encoding="utf-8")
    return tmp_path


class TestRunPytest:
    @pytest.mark.asyncio
    async def test_all_pass(self, tmp_path):
        _make_project(
            tmp_path,
            "def test_ok():\n    assert True\n",
        )
        rep = await run_pytest(tmp_path, timeout_sec=120)
        assert rep["executed"] is True
        assert rep["failed"] == 0 and rep["errors"] == 0
        assert rep["total"] >= 1
        assert rep["error"] is None
        assert "passed" in rep["logs"]

    @pytest.mark.asyncio
    async def test_failures_captured(self, tmp_path):
        _make_project(
            tmp_path,
            "def test_bad():\n    assert 1 == 2, '数值不相等'\n",
        )
        rep = await run_pytest(tmp_path, timeout_sec=120)
        assert rep["executed"] is True
        assert rep["failed"] >= 1
        assert rep["failures"], "失败明细不应为空"
        assert "test_bad" in rep["failures"][0]["id"]
        assert "数值不相等" in rep["failures"][0]["message"]

    @pytest.mark.asyncio
    async def test_no_tests_collected(self, tmp_path):
        # 目录里没有测试文件：executed=True 但 total=0
        rep = await run_pytest(tmp_path, timeout_sec=120)
        assert rep["executed"] is True
        assert rep["total"] == 0
        assert "未收集到任何测试用例" in rep["logs"]

    @pytest.mark.asyncio
    async def test_project_root_missing(self, tmp_path):
        rep = await run_pytest(tmp_path / "nope")
        assert rep["executed"] is False
        assert "不存在" in (rep["error"] or "")

    @pytest.mark.asyncio
    async def test_pytest_missing_env(self, tmp_path, monkeypatch):
        """python_exe 指向不存在的解释器 → executed=False 带原因。"""
        _make_project(tmp_path, "def test_ok():\n    assert True\n")
        rep = await run_pytest(
            tmp_path,
            python_exe=str(tmp_path / "no-such-python"),
            timeout_sec=60,
        )
        assert rep["executed"] is False
        assert rep["error"]

    @pytest.mark.asyncio
    async def test_timeout(self, tmp_path):
        _make_project(
            tmp_path,
            "import time\n\ndef test_hang():\n    time.sleep(30)\n",
        )
        rep = await run_pytest(tmp_path, timeout_sec=3)
        assert rep["executed"] is False
        assert "超时" in (rep["error"] or "")

    @pytest.mark.asyncio
    async def test_paths_scope(self, tmp_path):
        """paths 只跑指定目录。"""
        _make_project(tmp_path, "def test_a():\n    assert True\n")
        other = tmp_path / "other"
        other.mkdir()
        (other / "test_b.py").write_text("def test_b():\n    assert False\n", encoding="utf-8")
        rep = await run_pytest(tmp_path, paths=["tests"], timeout_sec=120)
        assert rep["executed"] is True
        assert rep["failed"] == 0


# ═══════════════════════════════════════════════════════════════════
# 编码 / 环境变量 / 禁止事项（中文测试环境）
# ═══════════════════════════════════════════════════════════════════

class TestEncodingAndEnv:
    @pytest.mark.asyncio
    async def test_chinese_output_decoded_by_child_encoding(self, tmp_path):
        """子进程被要求按 GBK 写中文（模拟代码页 936 的 Windows）：不能解成乱码。"""
        _make_project(
            tmp_path,
            "import sys\n"
            "def test_bad():\n"
            "    sys.stdout.buffer.write('前置日志：中文输出'.encode('gbk'))\n"
            "    sys.stdout.flush()\n"
            "    assert 1 == 2, '数值不相等'\n",
        )
        # 被测输出是 GBK 字节，而解释器声称的编码仍是本机默认 → 对不上时兜底替换，不崩
        rep = await run_pytest(tmp_path, timeout_sec=120, output_encoding="gbk")
        assert rep["executed"] is True and rep["output_encoding"] == "gbk"
        assert "前置日志：中文输出" in rep["logs"]
        assert "数值不相等" in rep["failures"][0]["message"]  # junit 是 UTF-8，不受影响

    @pytest.mark.asyncio
    async def test_env_vars_reach_child(self, tmp_path):
        _make_project(
            tmp_path,
            "import os\n\ndef test_env():\n"
            "    assert os.environ.get('DEVFLOW_TEST_MARKER') == '标记值', os.environ.get('DEVFLOW_TEST_MARKER')\n",
        )
        missing = await run_pytest(tmp_path, timeout_sec=120)
        assert missing["failed"] == 1
        ok = await run_pytest(tmp_path, timeout_sec=120, env_vars={"DEVFLOW_TEST_MARKER": "标记值"})
        assert ok["failed"] == 0 and ok["passed"] == 1

    @pytest.mark.asyncio
    async def test_output_encoding_follows_pythonioencoding(self, tmp_path):
        """环境变量里指定了 PYTHONIOENCODING：探测到的就是子进程实际会用的编码。"""
        _make_project(tmp_path, "def test_ok():\n    assert True\n")
        rep = await run_pytest(tmp_path, timeout_sec=120, env_vars={"PYTHONIOENCODING": "gbk"})
        assert rep["executed"] is True and rep["output_encoding"] == "gbk"

    @pytest.mark.asyncio
    async def test_banned_interpreter_refused(self, tmp_path):
        """解释器命中档案禁止工具：不起进程，executed=False 并说明原因。"""
        _make_project(tmp_path, "def test_ok():\n    assert True\n")
        rep = await run_pytest(
            tmp_path, timeout_sec=60,
            python_exe="C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
            profile={"banned_tools": ["powershell"]},
        )
        assert rep["executed"] is False and "禁止调用" in (rep["error"] or "")
        allowed = await run_pytest(tmp_path, timeout_sec=60, profile={"banned_tools": ["pwsh"]})
        assert allowed["executed"] is True

    @pytest.mark.asyncio
    async def test_probe_failure_falls_back_to_utf8(self, tmp_path, monkeypatch):
        _make_project(tmp_path, "def test_ok():\n    assert True\n")

        async def boom(*a, **k):
            raise OSError("probe failed")

        monkeypatch.setattr("devflow.test_runner._probe_stdout_encoding", boom)
        rep = await run_pytest(tmp_path, timeout_sec=120)
        assert rep["executed"] is True and rep["output_encoding"] == "utf-8"

    @pytest.mark.asyncio
    async def test_missing_interpreter_error(self, tmp_path):
        _make_project(tmp_path, "def test_ok():\n    assert True\n")
        rep = await run_pytest(tmp_path, python_exe=str(tmp_path / "no-such-python"), timeout_sec=60)
        assert rep["executed"] is False and "无法启动" in (rep["error"] or "")
