"""测试环境门禁（env_check → env_review）集成测试 + 档案消费（落盘 / 执行 / 指导注入）。

覆盖：门禁弹出条件（代码模式必弹 / 仅需求模式静默放行）、确认 / 跳过 / 重新预检 /
就地改档案 / 非法值回弹、预检缓存与崩溃可见、环节关闭回到旧行为、跳过制图路径；
以及下游真正按档案办事：新建文件编码与行尾、自动化模式决定跑不跑、
解释器与环境变量、三条设计链路与代码修改指令带上环境档案、编码守卫走通知渠道。
"""
from __future__ import annotations

import sys
import uuid
from typing import Any

import pytest
from langgraph.types import Command

import devflow.preflight
from devflow import testenv
from devflow.events import _events_for_update
from devflow.nodes import (
    make_apply_code_node,
    make_code_gen_node,
    make_test_gen_node,
    make_test_run_node,
)
from devflow.nodes.env_review import env_check_node, env_review_node, env_review_payload, route_after_env_review
from devflow.orchestrator import build_graph_with_providers, initial_state
from devflow.providers import MockCodeEdit, MockCodeGraphRender, MockCodeSearch, MockTestGen, Providers
from devflow.schemas import empty_requirement
from devflow.timetravel import CLEAR_VALUES, NODE_ORDER, downstream_fields
from tests.test_stage3_e2e import _mock_providers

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
        "project_context": "订单服务的升级，验证环境门禁",
        "target_modules": ["src/order.py"],
        "existing_code_accessible": bool(project_root),
        "io_constraints": {"input": "订单请求", "output": "处理结果"},
        "edge_cases": ["空订单"],
        "acceptance_criteria": ["订单正常落库"],
    })
    return req


def _config() -> dict[str, Any]:
    return {"configurable": {"thread_id": f"env-{uuid.uuid4().hex[:8]}"}}


def _stream(graph, config, payload) -> None:
    list(graph.stream(payload, config, stream_mode="updates"))


def _to_env_gate(graph, config, *, project_root: str = "/workspace/proj",
                 env_profile: dict | None = None, skip_graph: bool = False):
    """把流程推到环境门禁前：需求确认 → 图种类 → 制图 → 制图通过。"""
    state = initial_state()
    state["requirement"] = _requirement(project_root)
    if env_profile is not None:
        state["env_profile"] = env_profile
    _stream(graph, config, state)
    _stream(graph, config, Command(resume="confirm"))  # 需求确认
    if skip_graph:
        _stream(graph, config, Command(resume={"decision": "skip"}))
    else:
        _stream(graph, config, Command(resume="flowchart"))
        _stream(graph, config, Command(resume="approve"))  # 制图通过
    return graph.get_state(config)


def _interrupt_payload(snap) -> dict[str, Any]:
    return snap.tasks[0].interrupts[0].value


# ═══════════════════════════════════════════════════════════════════
# 门禁流程
# ═══════════════════════════════════════════════════════════════════

class TestGateFlow:
    def test_code_mode_always_pops_with_preflight(self, tmp_path):
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        snap = _to_env_gate(graph, config, project_root=str(tmp_path))
        assert "env_review" in (snap.next or [])
        vals = snap.values
        # 档案按已知信息自动填充并标注来源；预检报告已落 checkpoint
        assert vals["env_profile"]["platform"] == LOCAL and vals["env_profile"]["access"] == "local"
        assert vals["env_profile"]["change_scope"]["repo"] == str(tmp_path)
        assert "platform" in vals["env_profile"][testenv.AUTO_KEY]
        report = vals["env_preflight"]
        assert report["ran"] and report["mode"]["id"] == testenv.MODE_LOCAL_PYTEST
        assert report["fingerprint"] == testenv.profile_fingerprint(vals["env_profile"], vals["requirement"])
        payload = _interrupt_payload(snap)
        assert payload["type"] == "env_review" and "platform" in payload["seeded"]
        assert not vals["env_confirmed"]

    def test_confirm_with_fields_then_proceeds_to_code_search(self, tmp_path):
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        _to_env_gate(graph, config, project_root=str(tmp_path))
        _stream(graph, config, Command(resume={
            "decision": "confirm",
            "fields": {"platform": "windows", "encoding": "gbk",
                       "databases": "name=order_test kind=mysql host=127.0.0.1 port=3306 charset=gbk",
                       "prohibitions": ["禁止使用 PowerShell"], "banned_tools": ["PowerShell.EXE"]},
        }))
        snap = graph.get_state(config)
        vals = snap.values
        assert vals["env_confirmed"] and vals["env_decision"] == "confirm"
        assert vals["env_profile"]["platform"] == "windows"
        assert vals["env_profile"]["encoding"] == "gbk"
        assert vals["env_profile"]["databases"][0]["port"] == 3306
        assert vals["env_profile"]["banned_tools"] == ["powershell"]
        assert "platform" not in vals["env_profile"][testenv.AUTO_KEY]  # 亲手改过 → 不再是自动探测
        # 代码模式：环境确认后一路跑过代码检索 / 生成 / 落盘，停在清单路由门
        assert vals["code_context"] and "checklist_route_gate" in (snap.next or [])
        # 已确认过：节点再次经过时直接放行（回炉重跑不重复弹门禁）
        assert env_review_node(vals) == {}

    def test_skip_proceeds_without_claiming_confirmation(self, tmp_path):
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        _to_env_gate(graph, config, project_root=str(tmp_path))
        _stream(graph, config, Command(resume="skip"))
        vals = graph.get_state(config).values
        assert vals["env_confirmed"] and vals["env_decision"] == "skip"
        assert vals["code_context"] and "checklist_route_gate" in (graph.get_state(config).next or [])

    def test_recheck_reruns_preflight_and_pops_again(self, tmp_path):
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        snap = _to_env_gate(graph, config, project_root=str(tmp_path))
        first_fp = snap.values["env_preflight"]["fingerprint"]
        _stream(graph, config, Command(resume={
            "decision": "recheck", "fields": {"encoding": "utf-8", "toolchain": ["mysql"]},
        }))
        snap = graph.get_state(config)
        assert "env_review" in (snap.next or [])  # 重新预检后再弹
        assert not snap.values["env_confirmed"] and snap.values["env_decision"] == "recheck"
        report = snap.values["env_preflight"]
        assert report["fingerprint"] != first_fp  # 档案变了 → 报告重算
        assert "tool.mysql" in [c["id"] for c in report["checks"]]
        # 门禁重新挂起时 next 仍是 env_review（单次执行只有一个中断点，客户端靠 next 就能识别）
        assert snap.tasks[0].interrupts[0].value["type"] == "env_review"
        _stream(graph, config, Command(resume="confirm"))
        snap = graph.get_state(config)
        assert snap.values["env_decision"] == "confirm" and route_after_env_review(snap.values) == "code"

    def test_invalid_field_bounces_back_with_errors(self, tmp_path):
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        _to_env_gate(graph, config, project_root=str(tmp_path))
        _stream(graph, config, Command(resume={
            "decision": "confirm", "fields": {"platform": "win95", "databases": "name=x port=99999"},
        }))
        snap = graph.get_state(config)
        assert "env_review" in (snap.next or [])  # 没放行：带着错误清单重新挂起
        assert snap.values["env_decision"] == "recheck" and not snap.values["env_confirmed"]
        errors = _interrupt_payload(snap)["errors"]
        assert any("platform" in e for e in errors) and any("port" in e for e in errors)
        assert route_after_env_review(snap.values) == "recheck"
        # 非法档案不会白跑一遍预检（env_errors 非空时 env_check 直接放行回门禁）
        assert snap.values["env_preflight"] is not None
        # 只改对平台：端口仍然非法 → 继续带着剩下的错误回弹
        _stream(graph, config, Command(resume={"decision": "confirm", "fields": {"platform": "windows"}}))
        snap = graph.get_state(config)
        errors = _interrupt_payload(snap)["errors"]
        assert "env_review" in (snap.next or []) and len(errors) == 1 and "port" in errors[0]
        # 全部改对 → 放行，错误清单清空
        _stream(graph, config, Command(resume={"decision": "confirm", "fields": {"databases.0.port": 3306}}))
        vals = graph.get_state(config).values
        assert vals["env_confirmed"] and vals["env_decision"] == "confirm" and vals["env_errors"] == []
        assert vals["env_profile"]["platform"] == "windows" and vals["env_profile"]["databases"][0]["port"] == 3306

    def test_requirement_only_without_env_passes_silently(self):
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        snap = _to_env_gate(graph, config, project_root="")
        assert "checklist_route_gate" in (snap.next or [])  # 直接进清单路由
        assert snap.values["env_confirmed"] and snap.values["env_decision"] == "auto"
        assert snap.values["env_profile"] is None and snap.values["env_preflight"] is None

    def test_requirement_only_with_env_profile_pops(self):
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        profile = testenv.normalize_profile({"platform": "windows", "notes": "GBK 环境"})
        snap = _to_env_gate(graph, config, project_root="", env_profile=profile)
        assert "env_review" in (snap.next or [])
        assert snap.values["env_preflight"]["mode"]["id"] == testenv.MODE_MANUAL
        _stream(graph, config, Command(resume="confirm"))
        snap = graph.get_state(config)
        assert "checklist_route_gate" in (snap.next or [])  # 无代码 → 测试设计

    def test_skip_graph_path_goes_through_env_gate(self):
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        profile = testenv.normalize_profile({"platform": "windows"})
        snap = _to_env_gate(graph, config, project_root="", skip_graph=True, env_profile=profile)
        assert "env_review" in (snap.next or []) and snap.values["skip_graph"] is True

    def test_disabled_restores_legacy_flow(self, tmp_path, monkeypatch):
        from devflow.config import settings

        monkeypatch.setattr(settings, "ENV_REVIEW_ENABLED", False)
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        snap = _to_env_gate(graph, config, project_root=str(tmp_path))
        assert "checklist_route_gate" in (snap.next or [])  # 不弹环境门禁
        assert snap.values["env_preflight"] is None and snap.values["env_profile"] is None
        assert snap.values["env_decision"] == "disabled"

    def test_preflight_crash_is_visible_not_fatal(self, tmp_path, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("探测插件炸了")

        monkeypatch.setattr(devflow.preflight, "run_preflight", boom)
        graph = build_graph_with_providers(_mock_providers())
        config = _config()
        snap = _to_env_gate(graph, config, project_root=str(tmp_path))
        assert "env_review" in (snap.next or [])  # 流程没 abort
        report = snap.values["env_preflight"]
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
        assert env_check_node({**state, **out}) == {}  # 指纹没变：零重复探测
        assert len(calls) == 1
        # 项目根变了（换了被测项目）→ 重新预检
        moved = {**state, **out, "requirement": _requirement(str(tmp_path / "other"))}
        assert "env_preflight" in env_check_node(moved) and len(calls) == 2
        # 仅需求模式且没有环境信息：什么都不做
        assert env_check_node({"requirement": _requirement("")}) == {}


# ═══════════════════════════════════════════════════════════════════
# 载荷 / 路由 / 回退 / 事件
# ═══════════════════════════════════════════════════════════════════

class TestPlumbing:
    def test_payload_shape(self):
        profile = testenv.normalize_profile({"platform": "windows", "encoding": "gbk", "notes": "x"})
        state = {"requirement": _requirement(), "env_profile": profile, "env_preflight": None}
        payload = env_review_payload(state)
        assert payload["type"] == "env_review" and payload["mode"] == "with_code"
        assert payload["summary"] == "未执行环境预检"
        assert payload["automation"]["executable"] is False  # 非本机平台 → 本机不能代跑
        assert testenv.AUTO_KEY not in payload["profile"]
        assert [f["key"] for f in payload["fields"]] == [f["key"] for f in testenv.ENV_FIELD_SPEC]
        dbs = next(f for f in payload["fields"] if f["key"] == "databases")
        assert dbs["kind"] == "kvlist" and dbs["value"] == ""
        assert "no_powershell" in [s["id"] for s in payload["suggestions"]]

    def test_route(self):
        assert route_after_env_review({"env_decision": "recheck", "requirement": _requirement()}) == "recheck"
        assert route_after_env_review({"env_decision": "confirm", "requirement": _requirement()}) == "code"
        assert route_after_env_review({"env_decision": "confirm", "requirement": _requirement("")}) == "design"

    def test_timetravel_keeps_profile_but_resets_gate(self):
        order = list(NODE_ORDER)
        assert (order.index("graph_review") < order.index("env_check")
                < order.index("env_review") < order.index("code_search"))
        after_graph = downstream_fields("graph_review")
        assert {"env_preflight", "env_confirmed", "env_decision"} <= set(after_graph)
        assert "env_profile" not in after_graph  # 用户事实：回退不清
        after_check = downstream_fields("env_check")
        assert {"env_confirmed", "env_decision", "env_errors"} <= set(after_check)
        assert "env_preflight" not in after_check  # 是 env_check 自己的产出：回退锚点保留
        assert "env_preflight" in downstream_fields("requirement_review")
        for key in ("env_preflight", "env_confirmed", "env_decision", "env_errors"):
            assert key in CLEAR_VALUES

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
    @pytest.mark.asyncio
    async def test_llm_direct_design_prompt(self, monkeypatch):
        import devflow.providers.llm_testgen as lt

        seen: dict[str, str] = {}

        async def fake_invoke(**kw):
            seen["prompt"] = kw["user_prompt"]
            return {"overview": "o", "scenarios": [], "self_check": [], "summary": "s"}

        monkeypatch.setattr(lt, "invoke_json", fake_invoke)
        provider = lt.LlmTestGenProvider()
        await provider.generate("", ["端到端"], requirement=_requirement(""), env_guidance=GUIDE)
        assert GUIDE in seen["prompt"]
        await provider.generate("", ["端到端"], requirement=_requirement(""))
        assert "测试环境档案" not in seen["prompt"]

    def test_opencode_prompt_whole_and_feature(self):
        from devflow.feature_split import build_feature_design_prompt
        from devflow.providers.opencode import OpenCodeTestProvider

        provider = OpenCodeTestProvider(bin_path="opencode")
        base = dict(logic_graph=None, requirement=None, feedback=None, checklists=None,
                    doc_manifest=None, env_guidance=GUIDE)
        assert GUIDE in provider._build_prompt(["t"], feature=None, skill_paths=None, **base)
        feature = {"feature_id": "F1", "name": "下单"}
        assert GUIDE in provider._build_prompt(["t"], feature=feature, skill_paths=None, **base)
        # 功能点派发（opencode / pi 共用）：带档案才有这一段
        assert GUIDE not in build_feature_design_prompt(feature)
        assert GUIDE in build_feature_design_prompt(feature, env_guidance=GUIDE)
