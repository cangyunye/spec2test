"""test_script 节点测试：用例 → 按环境生成 pytest 套件 + 运行器，以及执行口径。

覆盖：生成成功（文件/conftest/运行器/README/提示词）、服务接口模式带 BASE_URL、
合规校验（路径/语法/交互/禁止工具）、LLM 失败如实退回、桌面模式不生成、
env 跳过不执行、生成脚本优先执行、服务不可达不跑、收集错误不回 code_gen、
导出脚本包（spec 产物 + Web zip）、事件与 timetravel。
"""
from __future__ import annotations

import io
import json
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from devflow import testenv
from devflow.auto_run import export_artifacts
from devflow.nodes import make_test_run_node, make_test_script_node
from devflow.nodes import test_script as ts_mod
from devflow.nodes.test_script import (
    GENERATED_FILE,
    SCRIPT_DIR,
    _GeneratedFile,
    _ScriptBundle,
    _validate_bundle,
)
from devflow.nodes.test_run import route_after_test_run
from devflow.timetravel import CLEAR_VALUES, NODE_ORDER

LOCAL = testenv.local_platform_id()
GOOD = (
    "import pytest\n\n\n"
    "def test_tc_001():\n"
    "    assert True\n\n\n"
    "def test_tc_002():\n"
    "    pytest.skip('无法自动化：需要人工确认')\n"
)


def _profile(**kw) -> dict[str, Any]:
    base = {"platform": LOCAL, "access": "local", "encoding": "utf-8"}
    base.update(kw)
    return testenv.normalize_profile(base)


def _state(project: Path, **kw) -> dict[str, Any]:
    state: dict[str, Any] = {
        "requirement": {
            "project_root": str(project), "existing_code_accessible": True,
            "target_modules": ["a.py"], "project_context": "订单导出演示",
            "io_constraints": {"input": "x", "output": "y"},
            "edge_cases": ["e"], "acceptance_criteria": ["a"],
        },
        "env_profile": _profile(),
        "env_preflight": {"ran": True, "detected": {
            "stack": ["python"], "project": {"encoding": "utf-8"}}},
        "test_report": {"test_cases": [
            {"case_id": "TC-001", "title": "导出成功", "steps": "调用导出", "expected": "返回 CSV"},
            {"case_id": "TC-002", "title": "空结果提示", "steps": "空列表导出", "expected": "提示无数据"},
        ]},
    }
    state.update(kw)
    return state


def _bundle(content: str = GOOD, path: str = GENERATED_FILE) -> dict[str, Any]:
    return {"files": [{"path": path, "content": content}], "notes": ["TC-002 无法自动化，已 skip"]}


class TestGenerate:
    def test_generates_suite_and_runners(self, tmp_path, monkeypatch):
        captured: dict[str, str] = {}

        async def fake_invoke(**kw):
            captured.update(kw)
            return _bundle()

        monkeypatch.setattr(ts_mod, "invoke_json", fake_invoke)
        out = make_test_script_node()(_state(tmp_path))
        scripts = out["test_scripts"]
        assert scripts["generated"] is True and scripts["mode"] == testenv.MODE_LOCAL_PYTEST
        sdir = Path(scripts["dir"])
        assert sdir == tmp_path / SCRIPT_DIR
        assert (sdir / GENERATED_FILE).read_text(encoding="utf-8") == GOOD
        assert "sys.path.insert" in (sdir / "conftest.py").read_text(encoding="utf-8")
        bat = (sdir / "run_tests.bat").read_bytes()
        assert bat.startswith(b"@echo off\r\n") and bat.count(b"\n") == bat.count(b"\r\n")
        bat.decode("ascii")  # 运行器保持纯 ASCII，cmd 下不挑代码页
        assert (sdir / "run_tests.sh").read_text(encoding="ascii").startswith("#!/bin/sh")
        readme = (sdir / "README.md").read_text(encoding="utf-8")
        assert "本机 pytest" in readme and "run_tests.bat" in readme and "订单导出演示" not in readme
        assert "TC-002 无法自动化" in readme  # 生成备注写进 README
        # 提示词带用例与模式说明，且不靠「测试架构师」身份串（避免 mock 抢答）
        assert "TC-001" in captured["user_prompt"] and "本机 pytest" in captured["user_prompt"]
        assert "测试自动化工程师" in captured["system_prompt"]
        assert "测试架构师" not in captured["system_prompt"]

    def test_service_api_prompt_has_base_url(self, tmp_path, monkeypatch):
        captured: dict[str, str] = {}

        async def fake_invoke(**kw):
            captured.update(kw)
            return _bundle()

        monkeypatch.setattr(ts_mod, "invoke_json", fake_invoke)
        profile = _profile(service_type="tomcat", deploy_form="web_service", components=[
            {"name": "订单服务", "base_url": "http://10.0.0.9:8080/order"}])
        out = make_test_script_node()(_state(tmp_path, env_profile=profile))
        assert out["test_scripts"]["mode"] == testenv.MODE_SERVICE_API
        assert "http://10.0.0.9:8080/order" in captured["user_prompt"]
        assert "httpx" in captured["user_prompt"]

    def test_desktop_mode_does_not_generate(self, tmp_path, monkeypatch):
        called = []

        async def fake_invoke(**kw):
            called.append(1)
            return _bundle()

        monkeypatch.setattr(ts_mod, "invoke_json", fake_invoke)
        out = make_test_script_node()(_state(
            tmp_path, env_profile=_profile(deploy_form="desktop_app")))
        assert out["test_scripts"]["generated"] is False
        assert "界面自动化" in out["test_scripts"]["reason"]
        assert called == []  # 不白花一次 LLM 调用

    def test_code_level_cases_also_generate(self, tmp_path, monkeypatch):
        """执行器已写测试代码的会话（代码级用例）同样能生成可执行脚本。"""
        captured: dict[str, str] = {}

        async def fake_invoke(**kw):
            captured.update(kw)
            return _bundle()

        monkeypatch.setattr(ts_mod, "invoke_json", fake_invoke)
        state = _state(tmp_path, test_report={"test_cases": [
            {"test_symbol": "test_export_ok", "test_file": "tests/test_order.py",
             "code_snippet": "def test_export_ok():\n    assert True"},
        ]})
        out = make_test_script_node()(state)
        assert out["test_scripts"]["generated"] is True
        assert "test_export_ok" in captured["user_prompt"]

    def test_requirement_only_skips(self, tmp_path):
        state = _state(tmp_path, requirement={"project_context": "x" * 10})
        assert make_test_script_node()(state) == {}

    def test_llm_failure_is_recorded_not_faked(self, tmp_path, monkeypatch):
        async def boom(**kw):
            raise RuntimeError("provider 全挂")

        monkeypatch.setattr(ts_mod, "invoke_json", boom)
        out = make_test_script_node()(_state(tmp_path))
        scripts = out["test_scripts"]
        assert scripts["generated"] is False and "脚本生成失败" in scripts["reason"]
        assert not (tmp_path / SCRIPT_DIR).exists()  # 失败不落半成品

    def test_invalid_output_rejected(self, tmp_path, monkeypatch):
        async def fake_invoke(**kw):
            return _bundle(content="def broken(:\n")

        monkeypatch.setattr(ts_mod, "invoke_json", fake_invoke)
        out = make_test_script_node()(_state(tmp_path))
        assert out["test_scripts"]["generated"] is False and "语法错误" in out["test_scripts"]["reason"]


class TestValidate:
    def _bundle_of(self, code: str, path: str = GENERATED_FILE) -> _ScriptBundle:
        return _ScriptBundle(files=[_GeneratedFile(path=path, content=code)])

    def test_accepts_good(self):
        files, err = _validate_bundle(self._bundle_of(GOOD), _profile())
        assert err is None and files and files[0]["path"] == GENERATED_FILE

    def test_rejects_bad_path(self):
        _, err = _validate_bundle(self._bundle_of(GOOD, "other.py"), _profile())
        assert err and "只允许生成" in err

    def test_rejects_interactive_and_shell(self):
        for code, token in (("x = input('?')\n", "input("),
                            ("import subprocess\nsubprocess.run('x', shell=True)\n", "shell=True"),
                            ("import sys\nsys.stdin.read()\n", "sys.stdin")):
            _, err = _validate_bundle(self._bundle_of("def test_a():\n    " + code.splitlines()[0] + "\n"), _profile())
            # 简单语句嵌进函数体会正常编译；换成模块级写法再校验
            _, err = _validate_bundle(self._bundle_of(code), _profile())
            assert err and token in err, (code, err)

    def test_rejects_banned_tool(self):
        profile = _profile(banned_tools=["powershell"])
        code = "import subprocess\nsubprocess.run(['powershell', '-c', 'x'])\n"
        _, err = _validate_bundle(self._bundle_of(code), profile)
        assert err and "禁止的工具" in err

    def test_rejects_empty_and_oversize(self):
        _, err = _validate_bundle(_ScriptBundle(files=[]), _profile())
        assert err and "没有产出" in err
        big = "def test_a():\n    pass\n" + "# " + "x" * 60000 + "\n"
        _, err = _validate_bundle(self._bundle_of(big), _profile())
        assert err and "过大" in err


class TestTestRunIntegration:
    def _run(self, fake: Any, state: dict[str, Any]) -> dict[str, Any]:
        return make_test_run_node()(state)

    def test_env_skip_means_deliver_only(self, tmp_path):
        out = self._run(None, _state(tmp_path, env_decision="skip",
                                     code_apply={"applied": True}))
        run = out["test_report"]["run"]
        assert run["executed"] is False and "未确认" in run["skip_reason"]

    def test_generated_scripts_take_priority(self, tmp_path, monkeypatch):
        sdir = tmp_path / SCRIPT_DIR
        sdir.mkdir()
        (sdir / GENERATED_FILE).write_text(GOOD, encoding="utf-8")
        calls: list[dict[str, Any]] = []

        async def fake_run(root, **kw):
            calls.append(kw)
            return {"executed": True, "passed": 1, "failed": 0, "errors": 0, "skipped": 1,
                    "total": 2, "duration_sec": 0.1, "logs": "ok", "failures": [],
                    "output_encoding": "utf-8"}

        monkeypatch.setattr("devflow.nodes.test_run.run_pytest", fake_run)
        out = self._run(None, _state(
            tmp_path, code_apply={"applied": True},
            test_scripts={"generated": True, "dir": str(sdir), "files": []}))
        assert calls and calls[0]["paths"] == [SCRIPT_DIR]
        run = out["test_report"]["run"]
        assert run["executed"] is True and run["script_generated"] is True

    def test_unreachable_service_skips(self, tmp_path, monkeypatch):
        async def must_not_run(*a, **k):
            raise AssertionError("服务不可达时不应起 pytest")

        monkeypatch.setattr("devflow.nodes.test_run.run_pytest", must_not_run)
        profile = _profile(service_type="tomcat",
                           components=[{"name": "订单服务", "base_url": "http://10.0.0.9:8080"}])
        out = self._run(None, _state(
            tmp_path, env_profile=profile, code_apply={"applied": True},
            env_preflight={"ran": True, "detected": {"stack": []},
                           "checks": [{"id": "reach.订单服务", "status": "warn",
                                       "detail": "订单服务（10.0.0.9:8080） 连接失败"}]}))
        run = out["test_report"]["run"]
        assert run["executed"] is False and "不可达" in run["skip_reason"]

    def test_mock_demo_script_runs_end_to_end(self, tmp_path):
        """无真实模型时 mock 也能产出可执行演示脚本，test_run 真实跑通（演示模式不卡死）。"""
        scripts = make_test_script_node()(_state(tmp_path))["test_scripts"]
        assert scripts["generated"] is True
        assert "test_tc_001" in (Path(scripts["dir"]) / GENERATED_FILE).read_text(encoding="utf-8")
        run = make_test_run_node()(_state(
            tmp_path, code_apply={"applied": True}, test_scripts=scripts,
        ))["test_report"]["run"]
        assert run["executed"] is True and run["failed"] == 0 and run["passed"] >= 1
        assert run["script_generated"] is True

    def test_collection_errors_from_generated_scripts_do_not_go_to_code_gen(self):
        state = {
            "test_scripts": {"generated": True, "dir": "/p/.devflow_tests"},
            "test_report": {"run": {"executed": True, "passed": 0, "failed": 0,
                                    "errors": 2, "total": 2}},
            "retry_count": {},
        }
        assert route_after_test_run(state) == "review_failed"
        # 非生成脚本的执行错误仍走原有修复循环
        state["test_scripts"] = {"generated": False}
        assert route_after_test_run(state) == "test_fail"


class TestPlumbing:
    def test_graph_and_timetravel(self):
        from devflow.orchestrator import build_graph_with_providers
        from tests.test_stage3_e2e import _mock_providers

        nodes = set(build_graph_with_providers(_mock_providers()).nodes.keys())
        assert "test_script" in nodes
        order = list(NODE_ORDER)
        assert order.index("test_gen") < order.index("test_script") < order.index("test_run")
        assert CLEAR_VALUES["test_scripts"] is None

    def test_event_artifact(self):
        from devflow.events import _events_for_update

        scripts = {"generated": True, "dir": "/p/.devflow_tests", "files": []}
        events = list(_events_for_update("test_script", {"test_scripts": scripts}))
        art = next(e for e in events if e["type"] == "artifact")
        assert art["kind"] == "test_scripts" and art["payload"] == scripts
        assert ("node_done", "自动化脚本") in [(e["type"], e.get("label")) for e in events]

    def test_export_artifacts_copies_scripts(self, tmp_path):
        sdir = tmp_path / SCRIPT_DIR
        sdir.mkdir()
        (sdir / GENERATED_FILE).write_text(GOOD, encoding="utf-8")
        state = {"test_scripts": {"generated": True, "dir": str(sdir), "files": []}}
        out = tmp_path / "out"
        files = export_artifacts(state, out)
        assert (out / "scripts" / GENERATED_FILE).is_file()
        assert json.loads((out / "test_scripts.json").read_text(encoding="utf-8"))["generated"] is True
        assert any(str(p).endswith("scripts") for p in files)

    def test_web_scripts_zip(self, tmp_path):
        from devflow.orchestrator import build_graph_with_providers, initial_state
        from web.server import app

        sdir = tmp_path / SCRIPT_DIR
        sdir.mkdir()
        (sdir / GENERATED_FILE).write_text(GOOD, encoding="utf-8")
        (sdir / "run_tests.bat").write_bytes(b"@echo off\r\n")
        tid = f"sc-{uuid.uuid4().hex[:8]}"
        graph = build_graph_with_providers()
        state = initial_state()
        state["test_scripts"] = {"generated": True, "dir": str(sdir), "files": []}
        graph.update_state({"configurable": {"thread_id": tid}}, state)

        client = TestClient(app)
        resp = client.get(f"/api/sessions/{tid}/export?format=scripts")
        assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/zip")
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            names = zf.namelist()
        assert f"scripts/{GENERATED_FILE}" in names and "scripts/run_tests.bat" in names

        empty_tid = f"sc-{uuid.uuid4().hex[:8]}"
        graph.update_state({"configurable": {"thread_id": empty_tid}}, initial_state())
        assert client.get(f"/api/sessions/{empty_tid}/export?format=scripts").status_code == 404
