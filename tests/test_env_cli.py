"""env CLI 子命令测试：check（预检结论与退出码）/ show（字段说明与 JSON）/ set（就地改档案）。"""
from __future__ import annotations

import json
import sys

import pytest
import typer

from devflow import preflight
from devflow.cli import env_check, env_set, env_show
from devflow.orchestrator import build_graph_with_providers, initial_state
from devflow.testenv import local_platform_id

LOCAL = local_platform_id()


@pytest.fixture(autouse=True)
def _tools_present(monkeypatch):
    monkeypatch.setattr(
        preflight, "find_tool",
        lambda n: (None, n) if n.startswith("no-such") else (f"/bin/{n}", n),
    )
    from devflow.config import settings

    monkeypatch.setattr(settings, "ENV_PREFLIGHT_VERSIONS", False)


def _make_session(tid: str, req: dict, env_profile: dict | None = None) -> None:
    graph = build_graph_with_providers()
    state = initial_state()
    state["requirement"] = req
    if env_profile is not None:
        state["env_profile"] = env_profile
    graph.update_state({"configurable": {"thread_id": tid}}, state)


def _req(project_root: str) -> dict:
    return {
        "project_root": project_root, "existing_code_accessible": True,
        "project_context": "环境 CLI 测试", "target_modules": ["a.py"],
        "io_constraints": {"input": "x", "output": "y"},
        "edge_cases": ["e"], "acceptance_criteria": ["a"],
    }


class TestEnvCheck:
    def test_standalone_ok(self, tmp_path):
        (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
        env_check(thread_id=None, project_root=str(tmp_path),
                  sets=[f"platform={LOCAL}", "access=local"], no_versions=True)

    def test_missing_tool_fails_with_exit_code(self, tmp_path):
        (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
        with pytest.raises(typer.Exit) as ei:
            env_check(thread_id=None, project_root=str(tmp_path),
                      sets=[f"platform={LOCAL}", "toolchain=no-such-tool-xyz"], no_versions=True)
        assert ei.value.exit_code == 1

    def test_session_profile_used(self, tmp_path):
        (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
        _make_session("env-cli-1", _req(str(tmp_path)),
                      env_profile={"platform": LOCAL, "toolchain": ["no-such-tool-xyz"]})
        with pytest.raises(typer.Exit) as ei:
            env_check(thread_id="env-cli-1", project_root=None, sets=None, no_versions=True)
        assert ei.value.exit_code == 1

    def test_requires_target(self):
        with pytest.raises(typer.Exit) as ei:
            env_check(thread_id=None, project_root=None, sets=None, no_versions=True)
        assert ei.value.exit_code == 1

    def test_unknown_session(self):
        with pytest.raises(typer.Exit) as ei:
            env_check(thread_id="no-such-thread", project_root=None, sets=None, no_versions=True)
        assert ei.value.exit_code == 1


class TestEnvShow:
    def test_field_help_without_session(self, capsys):
        env_show(thread_id=None, as_json=False)
        out = capsys.readouterr().out
        assert "platform" in out and "change_scope.base_ref" in out and "banned_tools" in out

    def test_session_json(self, tmp_path, capsys):
        _make_session("env-cli-2", _req(str(tmp_path)),
                      env_profile={"platform": "windows", "encoding": "gbk",
                                   "_auto": ["platform"], "notes": "档案"})
        env_show(thread_id="env-cli-2", as_json=True)
        payload = json.loads(capsys.readouterr().out)
        assert payload["profile"]["platform"] == "windows"
        assert payload["profile"]["encoding"] == "gbk"
        assert "_auto" not in payload["profile"]  # 内部标记不外泄

    def test_unknown_session(self):
        with pytest.raises(typer.Exit) as ei:
            env_show(thread_id="no-such-thread", as_json=False)
        assert ei.value.exit_code == 1


class TestEnvSet:
    def test_updates_profile_and_clears_confirmation(self, tmp_path):
        _make_session("env-cli-3", _req(str(tmp_path)),
                      env_profile={"platform": LOCAL, "encoding": "auto"})
        graph = build_graph_with_providers()
        graph.update_state({"configurable": {"thread_id": "env-cli-3"}},
                           {"env_confirmed": True, "env_decision": "confirm"})
        env_set(
            thread_id="env-cli-3",
            sets=["platform=windows", "encoding=gbk",
                  "databases=name=order_test kind=mysql host=127.0.0.1 port=3306 charset=gbk",
                  "change_scope.base_ref=abc1234"],
            adopt=["no_powershell"],
            recheck=False,
        )
        vals = graph.get_state({"configurable": {"thread_id": "env-cli-3"}}).values
        profile = vals["env_profile"]
        assert profile["platform"] == "windows" and profile["encoding"] == "gbk"
        assert profile["databases"] == [{"name": "order_test", "kind": "mysql", "host": "127.0.0.1",
                                         "port": 3306, "charset": "gbk"}]
        assert profile["change_scope"]["base_ref"] == "abc1234"
        assert profile["banned_tools"] == ["powershell", "pwsh"]  # 采纳「禁用 PowerShell」两件套
        assert any("PowerShell" in p for p in profile["prohibitions"])
        # 档案变了 → 确认标记清空、下一轮重新过门禁
        assert vals["env_confirmed"] is False and vals["env_decision"] is None
        assert vals["env_errors"] == []

    def test_recheck_saves_report(self, tmp_path):
        (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
        _make_session("env-cli-4", _req(str(tmp_path)))
        env_set(thread_id="env-cli-4", sets=[f"platform={LOCAL}"], adopt=None, recheck=True)
        vals = build_graph_with_providers().get_state({"configurable": {"thread_id": "env-cli-4"}}).values
        assert vals["env_preflight"]["ran"] is True
        assert "python.interpreter" in [c["id"] for c in vals["env_preflight"]["checks"]]

    def test_invalid_value_exit_code(self, tmp_path):
        _make_session("env-cli-5", _req(str(tmp_path)))
        with pytest.raises(typer.Exit) as ei:
            env_set(thread_id="env-cli-5", sets=["platform=win95"], adopt=None, recheck=False)
        assert ei.value.exit_code == 1
        vals = build_graph_with_providers().get_state({"configurable": {"thread_id": "env-cli-5"}}).values
        assert vals["env_profile"]["platform"] == "win95"  # 原样存下，由门禁要求修正
        assert vals["env_confirmed"] is False

    def test_no_arguments(self, tmp_path):
        _make_session("env-cli-6", _req(str(tmp_path)))
        with pytest.raises(typer.Exit) as ei:
            env_set(thread_id="env-cli-6", sets=None, adopt=None, recheck=False)
        assert ei.value.exit_code == 1


class TestAutoRunGate:
    def test_decide_gate_records_preflight_counts(self):
        from devflow.auto_run import decide_gate

        decision, why = decide_gate("env_review", {"env_preflight": {
            "ran": True, "counts": {"ok": 5, "warn": 2, "fail": 1},
            "mode": {"label": "服务接口测试"},
        }})
        assert decision == "confirm"
        assert "服务接口测试" in why and "1 项未通过" in why and "2 项警告" in why
        decision, why = decide_gate("env_review", {})
        assert decision == "confirm" and "预检未执行" in why

    def test_gate_in_auto_gate_list(self):
        from devflow.auto_run import _GATE_NODES

        assert "env_review" in _GATE_NODES
        assert _GATE_NODES.index("graph_review") < _GATE_NODES.index("env_review")
