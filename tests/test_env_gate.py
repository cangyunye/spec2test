"""测试环境预检（env_check 自动节点，非门禁）+ 档案消费（落盘 / 执行 / 指导注入）。

覆盖：预检自动落 state（不弹人工门禁）、预检缓存与崩溃可见、环节关闭、
下游真正按档案办事：新建文件编码与行尾、自动化模式决定跑不跑、
解释器与环境变量、三条设计链路与代码修改指令带上环境档案、编码守卫走通知渠道。
"""
from __future__ import annotations

import sys
from typing import Any

import pytest

import devflow.preflight
from devflow import testenv
from devflow.events import _events_for_update
from devflow.nodes import (
    make_apply_code_node,
    make_code_gen_node,
    make_test_gen_node,
    make_test_run_node,
)
from devflow.nodes.env_check import env_check_node
from devflow.orchestrator import build_graph_with_providers
from devflow.providers import MockCodeEdit, MockCodeGraphRender, MockCodeSearch, MockTestGen, Providers
from devflow.schemas import empty_requirement
from devflow.timetravel import CLEAR_VALUES, NODE_ORDER, downstream_fields

LOCAL = testenv.local_platform_id()
OTHER = "windows" if LOCAL != "windows" else "linux"


@pytest.fixture(autouse=True)
def _fast_preflight(monkeypatch):
    """预检不逐个取工具版本（省子进程）。"""
    from devflow.config import settings

    monkeypatch.setattr(settings, "ENV_PREFLIGHT_VERSIONS", False)
    monkeypatch.setattr(settings, "ENV_REVIEW_ENABLED", True)


def _requirement(project_root: str = "/workspace/proj") -> dict[str, Any]:
    req = empty_requirement()
    req.update({
        "req_type": "component_iteration",
        "project_root": project_root,
        "project_context": "订单服务的升级，验证环境预检",
        "target_modules": ["src/order.py"],
        "existing_code_accessible": bool(project_root),
        "io_constraints": {"input": "订单请求", "output": "处理结果"},
        "edge_cases": ["空订单"],
        "acceptance_criteria": ["订单正常落库"],
    })
    return req


# ═══════════════════════════════════════════════════════════════════
# 预检节点（自动，不弹门禁）
# ═══════════════════════════════════════════════════════════════════

class TestEnvCheck:
    def test_auto_seeds_profile_and_preflight(self, tmp_path):
        out = env_check_node({"requirement": _requirement(str(tmp_path))})
        assert out["env_profile"]
        assert out["env_preflight"]["ran"] is True
        assert out["current_stage"] == "search"

    def test_requirement_only_without_profile_sets_stage_only(self):
        out = env_check_node({"requirement": _requirement("")})
        assert out == {"current_stage": "test"}

    def test_disabled_skips_preflight(self, tmp_path, monkeypatch):
        from devflow.config import settings

        monkeypatch.setattr(settings, "ENV_REVIEW_ENABLED", False)
        out = env_check_node({"requirement": _requirement(str(tmp_path))})
        assert "env_preflight" not in out and out["current_stage"] == "search"

    def test_no_gate_in_graph(self):
        nodes = set(build_graph_with_providers().get_graph().nodes)
        assert "env_check" in nodes
        assert "env_review" not in nodes and "graph_review" not in nodes
        assert "graph_type_select" not in nodes

    def test_preflight_crash_is_visible_not_fatal(self, tmp_path, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("探测插件炸了")

        monkeypatch.setattr(devflow.preflight, "run_preflight", boom)
        out = env_check_node({"requirement": _requirement(str(tmp_path))})
        report = out["env_preflight"]
        assert report["ok"] is False and report["checks"][0]["id"] == "preflight.crash"
        assert "探测插件炸了" in report["checks"][0]["detail"]

    def test_preflight_cached_until_profile_or_root_changes(self, tmp_path, monkeypatch):
        """env_check 重入（回炉 / 回退再进来）：档案与项目根没变就不重新探测。"""
        calls: list[Any] = []
        real = devflow.preflight.run_preflight

        def counting(*a, **k):
            calls.append(a[0])
            return real(*a, **k)

        monkeypatch.setattr(devflow.preflight, "run_preflight", counting)
        state = {"requirement": _requirement(str(tmp_path))}
        out = env_check_node(state)
        assert "env_preflight" in out and out["env_preflight"]["ran"] and len(calls) == 1
        assert env_check_node({**state, **out}) == {"current_stage": "search"}  # 指纹没变：零重复探测
        assert len(calls) == 1
        # 项目根变了（换了被测项目）→ 重新预检
        moved = {**state, **out, "requirement": _requirement(str(tmp_path / "other"))}
        assert "env_preflight" in env_check_node(moved) and len(calls) == 2


# ═══════════════════════════════════════════════════════════════════
# 回退 / 事件
# ═══════════════════════════════════════════════════════════════════

class TestPlumbing:
    def test_timetravel_keeps_profile_but_resets_preflight(self):
        order = list(NODE_ORDER)
        assert order.index("requirement_review") < order.index("graph_generate") < order.index("env_check") < order.index("code_search")
        after_graph = downstream_fields("graph_generate")
        assert "env_preflight" in after_graph
        assert "env_profile" not in after_graph  # 用户事实：回退不清
        assert "env_preflight" not in downstream_fields("env_check")  # 是 env_check 自己的产出
        assert "env_preflight" in downstream_fields("requirement_review")
        assert "env_preflight" in CLEAR_VALUES

    def test_events(self):
        report = {"ran": True, "counts": {"fail": 0}, "checks": []}
        events = list(_events_for_update(
            "env_check", {"env_preflight": report, "env_profile": {"platform": "x"}}
        ))
        assert ("node_done", "环境预检") in [(e["type"], e.get("label")) for e in events]
        env_event = next(e for e in events if e["type"] == "artifact")
        assert env_event["kind"] == "env"
        assert env_event["payload"] == {"preflight": report, "profile": {"platform": "x"}}
        notice = {"id": "n1", "level": "warn", "text": "编码守卫", "at": 1.0}
        events = list(_events_for_update("code_gen", {"notices": [notice, "junk"]}))
        assert [e for e in events if e["type"] == "notice"] == [{"type": "notice", "notice": notice}]


# ═══════════════════════════════════════════════════════════════════
# 下游按档案办事
# ═══════════════════════════════════════════════════════════════════

def _providers_with(test_gen) -> Providers:
    return Providers(code_search=MockCodeSearch(), graph_render=MockCodeGraphRender(),
                     code_edit=MockCodeEdit(), test_gen=test_gen)


def _minimal_report(target_symbols):
    return {"session_id": "fake", "test_cases": [],
            "run": {"passed": 0, "failed": 0, "skipped": 0}, "target_symbols": target_symbols}


class TestDownstream:
    def test_apply_code_writes_new_file_with_profile_encoding(self, tmp_path):
        """GBK + Windows 档案：新建的 .bat 按 GBK / CRLF 落盘（旧实现一律 UTF-8 + LF）。"""
        profile = testenv.normalize_profile({"platform": "windows", "encoding": "gbk"})
        state = {
            "requirement": _requirement(str(tmp_path)),
            "env_profile": profile, "env_preflight": None,
            "code_changes": [{"file_path": "new.bat", "action": "create",
                              "content_after": "@echo off\necho 你好\n"}],
        }
        out = make_apply_code_node()(state)
        assert out["code_apply"]["applied"]
        assert (tmp_path / "new.bat").read_bytes() == "@echo off\r\necho 你好\r\n".encode("gbk")
        assert out["code_apply"]["files"][0]["encoding"] == "gbk"

    def test_apply_code_default_is_unchanged_without_profile(self, tmp_path):
        state = {"requirement": _requirement(str(tmp_path)),
                 "code_changes": [{"file_path": "n.py", "action": "create", "content_after": "x = '中文'\n"}]}
        make_apply_code_node()(state)
        assert (tmp_path / "n.py").read_bytes() == "x = '中文'\n".encode("utf-8")

    def test_run_skips_when_mode_not_executable(self, tmp_path):
        state = {
            "requirement": _requirement(str(tmp_path)),
            "env_profile": testenv.normalize_profile({"platform": OTHER, "access": "ssh"}),
            "code_apply": {"applied": True},
        }
        out = make_test_run_node()(state)
        assert out["test_report"]["run"]["executed"] is False
        assert "远程环境" in out["test_report"]["run"]["skip_reason"]
        assert out["current_stage"] == "review"

    def test_run_uses_profile_interpreter_and_env_vars(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_env.py").write_text(
            "import os\n\n\ndef test_env():\n    assert os.environ['ORDER_ENV'] == 'test'\n",
            encoding="utf-8",
        )
        state = {
            "requirement": _requirement(str(tmp_path)),
            "env_profile": testenv.normalize_profile({
                "platform": LOCAL, "python_exe": sys.executable, "env_vars": {"ORDER_ENV": "test"},
            }),
            "code_apply": {"applied": True},
        }
        run = make_test_run_node()(state)["test_report"]["run"]
        assert run["executed"] is True and run["failed"] == 0 and run["passed"] == 1
        assert run["output_encoding"]

    def test_run_refuses_banned_interpreter(self, tmp_path):
        state = {
            "requirement": _requirement(str(tmp_path)),
            "env_profile": testenv.normalize_profile({
                "python_exe": "powershell.exe", "banned_tools": ["powershell"],
            }),
            "code_apply": {"applied": True},
        }
        run = make_test_run_node()(state)["test_report"]["run"]
        assert run["executed"] is False and "禁止调用" in run["skip_reason"]

    def test_test_gen_receives_env_guidance(self, tmp_path):
        class Capturing:
            name = "fake_test_gen"

            def __init__(self):
                self.kw = None

            async def generate(self, project_root, target_symbols, **kw):
                self.kw = kw
                return _minimal_report(target_symbols)

        fake = Capturing()
        profile = testenv.normalize_profile({
            "platform": OTHER, "access": "ssh", "encoding": "gbk", "prohibitions": ["禁止使用 PowerShell"],
        })
        state = {
            "requirement": _requirement(str(tmp_path)), "env_profile": profile,
            "env_preflight": {"ran": True, "detected": {
                "scope": {"head": "abc1234", "changed_files": ["src/order.py"]}}},
            "code_changes": [{"file_path": "src/order.py"}],
        }
        make_test_gen_node(_providers_with(fake))(state)
        guidance = fake.kw["env_guidance"]
        assert "禁止使用 PowerShell" in guidance and "src/order.py" in guidance and "GBK" in guidance
        # 没有环境档案 → 空串，不占 prompt（老会话行为不变）
        make_test_gen_node(_providers_with(fake))({
            "requirement": _requirement(str(tmp_path)), "code_changes": [{"file_path": "a.py"}],
        })
        assert fake.kw["env_guidance"] == ""

    def test_code_gen_instruction_carries_guidance_and_guard_notices(self):
        class GuardedEdit:
            name = "fake_edit"

            def __init__(self, guard):
                self.instruction = ""
                self.guard = guard

            async def generate(self, project_root, instruction, **kw):
                self.instruction = instruction
                result = {"session_id": None, "changes": [], "lint": [], "lint_passed": True}
                if self.guard:
                    result["encoding_guard"] = [
                        {"path": "cfg.ini", "kind": "reencoded", "action": "repaired",
                         "detail": "GBK → UTF-8，已按原编码/原行尾写回"}
                    ]
                return result

        profile = testenv.normalize_profile({"encoding": "gbk", "banned_tools": ["powershell"],
                                             "prohibitions": ["禁止使用 PowerShell"]})
        state = {
            "requirement": _requirement("/p"), "env_profile": profile,
            "logic_graph": {"nodes": [{"node_id": "n-1", "label": "下单", "is_modified": True}], "edges": []},
            "notices": [{"id": "old", "level": "info", "text": "旧通知", "at": 1}],
        }
        edit = GuardedEdit(guard=True)
        node = make_code_gen_node(Providers(code_search=MockCodeSearch(), graph_render=MockCodeGraphRender(),
                                            code_edit=edit, test_gen=MockTestGen()))
        out = node(state)
        assert "测试环境档案" in edit.instruction and "禁止使用 PowerShell" in edit.instruction
        assert "禁止调用工具：powershell" in edit.instruction
        notices = out["notices"]
        assert notices[0]["id"] == "old" and "编码守卫：cfg.ini" in notices[1]["text"]
        assert notices[1]["level"] == "warn"
        # 没触发守卫：不动 notices 键
        edit.guard = False
        assert "notices" not in node(state)


# ═══════════════════════════════════════════════════════════════════
# 三条设计链路都带上环境档案
# ═══════════════════════════════════════════════════════════════════

GUIDE = "【测试环境档案】\n- 编码：GBK——读写文件必须保持 GBK、禁止另存为别的编码"


class TestPromptInjection:
    def test_feature_design_prompt_carries_env_guidance(self):
        from devflow.feature_split import build_feature_design_prompt

        feature = {"feature_id": "F1", "name": "下单"}
        assert GUIDE not in build_feature_design_prompt(feature)
        assert GUIDE in build_feature_design_prompt(feature, env_guidance=GUIDE)
