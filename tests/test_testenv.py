"""testenv 单元测试：档案归一/赋值、自动填充、自动化模式推导、编码口径、命令守卫、指导文本。"""
from __future__ import annotations

import pytest

from devflow import testenv
from devflow.testenv import (
    AUTO_KEY,
    MODE_DESKTOP_UI,
    MODE_LOCAL_PYTEST,
    MODE_MANUAL,
    MODE_REMOTE,
    MODE_SCRIPT,
    MODE_SERVICE_API,
    adopt_prohibition,
    apply_env_assignments,
    apply_env_fields,
    banned_tools,
    derive_automation_mode,
    detect_stack,
    effective_encoding,
    effective_newline,
    empty_profile,
    format_kv_lines,
    gate_summary,
    get_path,
    guard_command,
    is_remote,
    mode_executability,
    normalize_profile,
    parse_kv_lines,
    profile_fingerprint,
    profile_is_empty,
    public_profile,
    render_env_guidance,
    seed_profile,
    set_path,
    suggested_prohibitions,
    validate_profile,
)


def _full_profile() -> dict:
    return normalize_profile({
        "platform": "windows",
        "access": "ssh",
        "host": "192.168.1.20",
        "deploy_form": "web_service",
        "service_type": "tomcat",
        "components": [{
            "name": "订单服务", "kind": "service", "deploy_dir": "D:/tomcat/webapps/order",
            "start": "startup.bat", "restart": "重启 Tomcat", "log": "D:/tomcat/logs/catalina.log",
            "port": 8080, "base_url": "http://192.168.1.20:8080/order",
        }],
        "databases": [{"name": "order_test", "kind": "mysql", "host": "192.168.1.20",
                       "port": 3306, "charset": "gbk"}],
        "change_scope": {"repo": "/repo/order", "branch": "release/2.3", "base_ref": "v2.2.0"},
        "toolchain": ["python", "mysql"],
        "prohibitions": ["禁止使用 PowerShell"],
        "banned_tools": ["PowerShell.EXE"],
        "encoding": "gbk",
        "python_exe": "C:/venv/Scripts/python.exe",
        "env_vars": {"ENV": "test"},
        "notes": "测试账号见 wiki",
    })


# ═══════════════════════════════════════════════════════════════════
# 归一 / 校验
# ═══════════════════════════════════════════════════════════════════

class TestNormalize:
    def test_empty_gets_full_shape(self):
        prof = normalize_profile(None)
        assert prof == empty_profile()
        assert profile_is_empty(prof)
        assert profile_is_empty(None)

    def test_strings_stripped_lists_typed_unknown_keys_dropped(self):
        prof = normalize_profile({
            "platform": " windows ", "toolchain": "python", "prohibited": "x",
            "components": [{"name": "a"}, "junk", None],
        })
        assert prof["platform"] == "windows"
        assert prof["toolchain"] == ["python"]
        assert prof["components"] == [{"name": "a"}]
        assert "prohibited" not in prof
        assert not profile_is_empty(prof)

    def test_banned_tools_normalized(self):
        prof = normalize_profile({"banned_tools": ["PowerShell.EXE", "C:\\Windows\\pwsh.exe", "cmd ", ""]})
        assert prof["banned_tools"] == ["cmd", "powershell", "pwsh"]
        assert banned_tools({"banned_tools": ["BASH"]}) == ["bash"]

    def test_encoding_alias_and_auto(self):
        assert normalize_profile({"encoding": "cp936"})["encoding"] == "cp936"
        assert normalize_profile({"encoding": "GB2312"})["encoding"] == "gbk"
        assert normalize_profile({"encoding": "auto"})["encoding"] == "auto"
        # 不认识的编码名原样保留 → 由 validate 报错（不静默换成别的编码）
        assert normalize_profile({"encoding": "gbk-99"})["encoding"] == "gbk-99"

    def test_change_scope_and_env_vars(self):
        prof = normalize_profile({"change_scope": {"repo": " /r ", "paths": ["a", " ", "b"]},
                                  "env_vars": {"A": 1, "B": None}})
        assert prof["change_scope"] == {"repo": "/r", "branch": "", "base_ref": "", "head_ref": "",
                                        "paths": ["a", "b"]}
        assert prof["env_vars"] == {"A": "1", "B": ""}
        assert normalize_profile({"change_scope": {"repo": ""}})["change_scope"] == {}

    def test_validate(self):
        assert validate_profile(_full_profile()) == []
        errors = validate_profile({
            "platform": "win", "encoding": "gbk-99", "access": "teleport",
            "databases": [{"port": "3306"}, {"port": 70000, "charset": "nope"}],
            "components": ["纯字符串"],
        })
        joined = "\n".join(errors)
        for fragment in ("platform:", "encoding:", "access:", "databases[0].port:",
                         "databases[1].port:", "charset:", "components[0]:"):
            assert fragment in joined, fragment


# ═══════════════════════════════════════════════════════════════════
# 点路径 / k=v 行 / 赋值
# ═══════════════════════════════════════════════════════════════════

class TestPaths:
    def test_get_set_nested(self):
        prof = empty_profile()
        set_path(prof, "change_scope.base_ref", "abc123")
        set_path(prof, "databases", [{"name": "o"}])
        set_path(prof, "databases.0.port", 3306)
        set_path(prof, "databases.1.host", "10.0.0.5")
        assert get_path(prof, "change_scope.base_ref") == "abc123"
        assert get_path(prof, "databases.0.port") == 3306
        assert prof["databases"][1] == {"host": "10.0.0.5"}
        assert get_path(prof, "nope.x") is None
        assert get_path(prof, "databases.9.port") is None

    def test_kv_round_trip(self):
        text = (
            'name=订单服务 kind=service port=8080 start="./run.sh"\n'
            'name=日志 kind=file log="D:\\Program Files\\tomcat\\logs\\catalina.log"\n'
            "- name=临时 值='a b'\n"
            "纯文本没有等号\n"
        )
        items = parse_kv_lines(text)
        assert items[0] == {"name": "订单服务", "kind": "service", "port": 8080, "start": "./run.sh"}
        assert items[1]["log"] == "D:\\Program Files\\tomcat\\logs\\catalina.log"
        assert items[2] == {"name": "临时", "值": "a b"}
        assert items[3] == {"name": "纯文本没有等号"}
        again = parse_kv_lines(format_kv_lines(items))
        assert again == items

    def test_env_lines(self):
        from devflow.testenv import format_env_lines, parse_env_lines

        assert parse_env_lines("A=1\n# 注释\n B = x y \n坏行\n") == {"A": "1", "B": "x y"}
        assert parse_env_lines(format_env_lines({"A": "1", "B": "x y"})) == {"A": "1", "B": "x y"}

    def test_coerce_assignment(self):
        assert testenv.coerce_assignment("toolchain", "python\nnode; go") == ["python", "node", "go"]
        assert testenv.coerce_assignment("toolchain", '["python"]') == ["python"]
        assert testenv.coerce_assignment("toolchain", "") == []
        assert testenv.coerce_assignment("databases", "name=o kind=mysql port=3306") == [
            {"name": "o", "kind": "mysql", "port": 3306}]
        assert testenv.coerce_assignment("databases", '[{"name": "o"}]') == [{"name": "o"}]
        assert testenv.coerce_assignment("env_vars", "A=1\nB=2") == {"A": "1", "B": "2"}
        assert testenv.coerce_assignment("deploy_form", "桌面应用") == "desktop_app"
        assert testenv.coerce_assignment("deploy_form", "web_service") == "web_service"
        assert testenv.coerce_assignment("platform", "") == ""
        assert testenv.coerce_assignment("notes", "  随手写的备注  ") == "  随手写的备注  "

    def test_apply_fields_clears_auto_marks(self):
        seeded = seed_profile({"project_root": "/r", "existing_code_accessible": True})
        assert seeded[AUTO_KEY] == ["platform", "access", "change_scope.repo"]
        out = apply_env_fields(seeded, {"platform": "windows", "databases": "name=o port=3306"})
        assert out["platform"] == "windows" and out["databases"] == [{"name": "o", "port": 3306}]
        assert out[AUTO_KEY] == ["access", "change_scope.repo"]  # 只动了 platform
        # 机器标记不可被外部赋值伪造
        forged = apply_env_fields(seeded, {AUTO_KEY: ["encoding"]})
        assert forged[AUTO_KEY] == seeded[AUTO_KEY]

    def test_apply_assignments(self):
        prof = apply_env_assignments(None, [
            "platform=windows", 'databases=[{"name":"o","kind":"mysql"}]',
            "change_scope.base_ref=abc123", "encoding=gbk",
        ])
        assert prof["platform"] == "windows" and prof["encoding"] == "gbk"
        assert prof["databases"][0]["kind"] == "mysql"
        assert prof["change_scope"]["base_ref"] == "abc123"
        with pytest.raises(ValueError, match="key=value"):
            apply_env_assignments(None, ["platform"])
        with pytest.raises(ValueError, match="不能为空"):
            apply_env_assignments(None, ["=windows"])

    def test_fingerprint_ignores_auto_marks(self):
        a = seed_profile({"project_root": "/r", "existing_code_accessible": True})
        b = dict(a)
        b[AUTO_KEY] = []
        assert profile_fingerprint(a) == profile_fingerprint(b)
        assert profile_fingerprint(a) != profile_fingerprint({**a, "platform": "linux"})
        assert profile_fingerprint(a, {"project_root": "/r"}) != profile_fingerprint(
            a, {"project_root": "/other"})

    def test_public_profile_strips_auto(self):
        a = seed_profile({"project_root": "/r", "existing_code_accessible": True})
        assert AUTO_KEY not in public_profile(a) and AUTO_KEY in a


# ═══════════════════════════════════════════════════════════════════
# 自动填充
# ═══════════════════════════════════════════════════════════════════

class TestSeed:
    def test_requirement_only_has_no_env(self):
        assert seed_profile({"project_context": "x" * 10, "existing_code_accessible": False}) is None

    def test_python_project(self, tmp_path):
        (tmp_path / "requirements.txt").write_text("", encoding="utf-8")
        prof = seed_profile({"project_root": str(tmp_path), "existing_code_accessible": True})
        assert prof["platform"] == testenv.local_platform_id() and prof["access"] == "local"
        assert prof["change_scope"]["repo"] == str(tmp_path)
        assert prof["deploy_form"] == "" and prof["service_type"] == ""
        assert sorted(detect_stack(tmp_path)) == ["python"]

    def test_java_webapp_seeds_tomcat(self, tmp_path):
        (tmp_path / "pom.xml").write_text("", encoding="utf-8")
        (tmp_path / "src" / "main" / "webapp" / "WEB-INF").mkdir(parents=True)
        prof = seed_profile({"project_root": str(tmp_path), "existing_code_accessible": True})
        assert (prof["deploy_form"], prof["service_type"]) == ("web_service", "tomcat")
        assert "deploy_form" in prof[AUTO_KEY] and "service_type" in prof[AUTO_KEY]

    def test_missing_root_is_safe(self, tmp_path):
        prof = seed_profile({"project_root": str(tmp_path / "nope"), "existing_code_accessible": True})
        assert prof["change_scope"]["repo"] == str(tmp_path / "nope")
        assert detect_stack(tmp_path / "nope") == []


# ═══════════════════════════════════════════════════════════════════
# 自动化模式
# ═══════════════════════════════════════════════════════════════════

LOCAL = testenv.local_platform_id()
OTHER = "windows" if LOCAL != "windows" else "linux"


class TestAutomationMode:
    def test_no_code_is_manual(self):
        assert derive_automation_mode(_full_profile(), has_code=False) == MODE_MANUAL
        assert mode_executability(MODE_MANUAL, None) == (False, "未提供项目代码，测试用例由人工执行")

    def test_blank_profile_keeps_legacy_local_pytest(self):
        """没有环境档案的老会话 / 仅填充了平台：行为与从前一致（本机 pytest）。"""
        assert derive_automation_mode(None, has_code=True) == MODE_LOCAL_PYTEST
        assert derive_automation_mode({"platform": LOCAL, "access": "local"}, has_code=True) == MODE_LOCAL_PYTEST
        assert derive_automation_mode({"deploy_form": "library"}, has_code=True) == MODE_LOCAL_PYTEST
        assert mode_executability(MODE_LOCAL_PYTEST, {}) == (True, "本机 pytest 执行")

    def test_remote_by_access_or_platform(self):
        assert derive_automation_mode({"access": "ssh"}, has_code=True) == MODE_REMOTE
        assert derive_automation_mode({"platform": OTHER}, has_code=True) == MODE_REMOTE
        assert derive_automation_mode({"platform": OTHER, "deploy_form": "web_service"}, has_code=True) == MODE_REMOTE
        assert is_remote({"access": "local", "platform": OTHER}) is True
        assert is_remote({"platform": "unknown"}) is False
        assert mode_executability(MODE_REMOTE, {})[0] is False

    def test_script_forms(self):
        for prof in ({"deploy_form": "script"}, {"deploy_form": "cli"}, {"service_type": "script"}):
            assert derive_automation_mode(prof, has_code=True) == MODE_SCRIPT, prof
        assert mode_executability(MODE_SCRIPT, {})[0] is True

    def test_service_api_and_endpoints(self):
        prof = {"deploy_form": "web_service", "service_type": "tomcat"}
        assert derive_automation_mode(prof, has_code=True) == MODE_SERVICE_API
        # Python Web 项目默认仍按本机 pytest（可直接导入测试），除非明确是部署型服务
        assert derive_automation_mode(
            {"deploy_form": "web_service"}, has_code=True, stack=["python"]
        ) == MODE_LOCAL_PYTEST
        assert derive_automation_mode(
            {"deploy_form": "background_service", "service_type": "docker"}, has_code=True, stack=["python"]
        ) == MODE_SERVICE_API
        ok, _ = mode_executability(MODE_SERVICE_API, _full_profile())
        assert ok is True
        no_url, reason = mode_executability(MODE_SERVICE_API, prof)
        assert no_url is False and "base_url" in reason

    def test_desktop_ui(self):
        assert derive_automation_mode({"deploy_form": "desktop_app"}, has_code=True) == MODE_DESKTOP_UI
        assert mode_executability(MODE_DESKTOP_UI, {})[0] is False

    def test_redeploy_note(self):
        assert testenv.redeploy_note(_full_profile()) == "订单服务：重启 Tomcat"
        assert testenv.redeploy_note({"components": [{"name": "x"}]}) is None


# ═══════════════════════════════════════════════════════════════════
# 生效口径 / 命令守卫
# ═══════════════════════════════════════════════════════════════════

class TestEffective:
    def test_encoding(self):
        detected = {"project": {"encoding": "gbk"}}
        assert effective_encoding({"encoding": "gbk"}, {"project": {"encoding": "utf-8"}}) == ("gbk", "declared")
        assert effective_encoding({"encoding": "auto"}, detected) == ("gbk", "detected")
        assert effective_encoding(None, detected) == ("gbk", "detected")
        assert effective_encoding(None, {"project": {"encoding": "mixed"}}) == ("utf-8", "default")
        assert effective_encoding({"encoding": "cp936"}, None) == ("cp936", "declared")

    def test_newline(self):
        assert effective_newline({"platform": "windows"}, None)[0] == "crlf"
        assert effective_newline({}, {"project": {"newline": "crlf"}}) == ("crlf", "detected")
        assert effective_newline({}, None) == ("lf", "default")

    def test_guard_command(self):
        prof = {"banned_tools": ["powershell", "pwsh"]}
        assert guard_command(["powershell", "-c", "x"], prof) == "powershell"
        assert guard_command(["C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\PowerShell.EXE"], prof) == "powershell"
        assert guard_command(["PWSH.EXE"], prof) == "pwsh"
        assert guard_command(["python", "-m", "pytest"], prof) is None
        assert guard_command([], prof) is None and guard_command(None, prof) is None
        assert guard_command(["pwsh"], None) is None


# ═══════════════════════════════════════════════════════════════════
# 禁止事项建议 / 指导文本
# ═══════════════════════════════════════════════════════════════════

class TestProhibitions:
    def test_suggestions_follow_platform_and_skip_adopted(self):
        prof = {"platform": "windows"}
        ids = [s["id"] for s in suggested_prohibitions(prof)]
        assert "no_powershell" in ids and "no_prod_data" in ids and "no_root_write" not in ids
        out = adopt_prohibition(prof, "no_powershell")
        assert any("PowerShell" in p for p in out["prohibitions"])
        assert out["banned_tools"] == ["powershell", "pwsh"]
        assert "no_powershell" not in [s["id"] for s in suggested_prohibitions(out)]
        # 未知 id 原样返回
        assert adopt_prohibition(prof, "nope")["prohibitions"] == []

    def test_adopt_adds_tools_without_dropping_existing(self):
        prof = normalize_profile({"banned_tools": ["cmd"], "prohibitions": ["自定义约束"]})
        out = adopt_prohibition(prof, "no_interactive")
        assert out["banned_tools"] == ["cmd"] and out["prohibitions"][0] == "自定义约束"


class TestGuidance:
    def test_empty_profile_renders_nothing(self):
        assert render_env_guidance(None) == ""
        assert render_env_guidance(empty_profile()) == ""

    def test_full_guidance_covers_every_section(self):
        preflight = {
            "ran": True,
            "checks": [{"id": "tool.mysql", "status": "fail"}],
            "detected": {"scope": {"head": "abc1234", "changed_files": ["src/a.py", "cfg.ini"]}},
        }
        text = render_env_guidance(_full_profile(), preflight=preflight, has_code=True)
        assert text.startswith("【测试环境档案")
        for fragment in (
            "Windows", "SSH 远程", "192.168.1.20", "Web 服务", "Tomcat",
            "远程环境",  # access=ssh → 远程模式
            "订单服务", "restart=重启 Tomcat", "port=8080",
            "order_test", "kind=mysql", "charset=gbk",
            "base_ref=v2.2.0", "HEAD=abc1234", "src/a.py",
            "GBK", "禁止另存为别的编码", "行尾 CRLF",
            "禁止使用 PowerShell", "禁止调用工具：powershell",
            "测试所需工具：python、mysql", "预检未就位：mysql",
            "ENV=test", "测试账号见 wiki",
        ):
            assert fragment in text, fragment
        # 自动填充标记不外泄
        assert AUTO_KEY not in text

    def test_service_mode_states_redeploy_requirement(self):
        prof = {"platform": LOCAL, "access": "local", "deploy_form": "web_service",
                "service_type": "tomcat", "components": [{"name": "s", "base_url": "http://x:8080"}]}
        text = render_env_guidance(prof, has_code=True)
        assert "服务接口测试" in text and "不会自动作用于运行中的服务" in text
        assert "可带过去执行" not in text

    def test_manual_mode_for_requirement_only(self):
        text = render_env_guidance({"platform": "windows", "notes": "GBK 环境"}, has_code=False)
        assert "人工执行用例" in text and "GBK 环境" in text

    def test_long_file_list_is_capped(self):
        files = [f"src/f{i}.py" for i in range(40)]
        text = render_env_guidance({"platform": LOCAL}, preflight={
            "ran": True, "detected": {"scope": {"changed_files": files}},
        })
        assert "共 40 个" in text and "src/f29.py" in text and "src/f30.py" not in text

    def test_gate_summary(self):
        assert gate_summary(None) == "未执行环境预检"
        assert gate_summary({"ran": False}) == "未执行环境预检"
        assert "2 项未通过" in gate_summary({"ran": True, "counts": {"fail": 2, "warn": 1}})
        assert "1 项警告" in gate_summary({"ran": True, "counts": {"fail": 0, "warn": 1}})
        assert "通过" in gate_summary({"ran": True, "counts": {}})
