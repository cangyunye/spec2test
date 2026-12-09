"""preflight 单元测试：工具链 / Python 探测 / 编码抽样 / 变更范围 / 可达性 / 禁止事项 / 汇总报告。"""
from __future__ import annotations

import http.server
import socket
import sys
import threading
from pathlib import Path

import pytest

from devflow import preflight
from devflow.preflight import (
    check_encoding,
    check_mode,
    check_platform,
    check_prohibitions,
    check_python,
    check_reachability,
    check_scope,
    check_tools,
    find_tool,
    http_reachable,
    required_tools,
    run_preflight,
    survey_encodings,
    tcp_reachable,
)
from devflow.testenv import MODE_LOCAL_PYTEST, MODE_MANUAL, MODE_REMOTE, MODE_SERVICE_API

LOCAL = "macos" if sys.platform == "darwin" else "linux" if sys.platform.startswith("linux") else "windows"
OTHER = "windows" if LOCAL != "windows" else "linux"
HOST = {"system": "TestOS", "ansi_code_page": None}


def _status(checks, check_id: str) -> tuple[str, str]:
    for c in checks if isinstance(checks, list) else [checks]:
        if c["id"] == check_id:
            return c["status"], c["detail"]
    raise AssertionError(f"缺少检查项 {check_id}")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ═══════════════════════════════════════════════════════════════════
# 工具链
# ═══════════════════════════════════════════════════════════════════

class TestTools:
    def test_required_and_recommended(self):
        req, rec = required_tools(MODE_LOCAL_PYTEST, "linux", has_repo=True, access="local")
        assert req == ["git"] and "rg" in rec and "fd" in rec and "jq" in rec and "curl" in rec
        assert "bash" not in rec
        req, rec = required_tools(MODE_LOCAL_PYTEST, "windows", has_repo=False, access="ssh")
        assert req == [] and "bash" in rec and "ssh" in rec
        assert required_tools(MODE_MANUAL, "linux", has_repo=False, access="local")[0] == []

    def test_find_tool_catalog_and_generic(self, monkeypatch):
        seen: list[str] = []

        def fake_which(name):
            seen.append(name)
            return f"/bin/{name}" if name == "python" else None

        monkeypatch.setattr(preflight.shutil, "which", fake_which)
        path, alias = find_tool("python")
        assert (path, alias) == ("/bin/python", "python") and seen == ["python3", "python"]
        assert find_tool("somecustom")[0] is None
        monkeypatch.setattr(preflight.shutil, "which", lambda name: "/x/" + name)
        assert find_tool("somecustom") == ("/x/somecustom", "somecustom")

    def test_tool_version_never_raises(self, monkeypatch):
        monkeypatch.setattr(preflight, "_run", lambda *a, **k: (0, "git version 2.55.0\n", ""))
        assert preflight.tool_version("/bin/git", "git") == "git version 2.55.0"
        monkeypatch.setattr(preflight, "_run", lambda *a, **k: (None, "", "执行超时"))
        assert preflight.tool_version("/bin/git", "git") == ""
        assert "ripgrep" in preflight.tool_hint("rg") and "mytool" in preflight.tool_hint("mytool")

    def test_run_missing_and_timeout(self):
        assert preflight._run(["no-such-bin-xyz"])[0] is None
        assert "未找到" in preflight._run(["no-such-bin-xyz"])[2]
        rc, out, _ = preflight._run([sys.executable, "-c", "print('中文')"])
        assert rc == 0 and out.strip() == "中文"
        rc, _, err = preflight._run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.5)
        assert rc is None and "超时" in err

    def test_check_tools_severity(self, monkeypatch):
        present = {"git", "rg"}
        monkeypatch.setattr(preflight, "find_tool", lambda n: (f"/bin/{n}", n) if n in present else (None, n))
        checks = check_tools(
            {"toolchain": ["mysql", "rg.exe"], "platform": "windows"}, MODE_LOCAL_PYTEST,
            has_repo=True, with_versions=False,
        )
        assert _status(checks, "tool.mysql")[0] == "fail"      # 档案声明必需 → 缺失即未通过
        assert _status(checks, "tool.rg")[0] == "ok"           # .exe 后缀归一
        assert _status(checks, "tool.git")[0] == "ok"
        assert _status(checks, "tool.fd")[0] == "warn"         # 常用工具缺失只是警告
        assert _status(checks, "tool.bash")[0] == "warn"
        assert len([c for c in checks if c["id"] == "tool.rg"]) == 1  # 声明过的不再按建议重复检查

    def test_git_missing_makes_scope_skip(self, monkeypatch):
        monkeypatch.setattr(preflight, "find_tool", lambda n: (None, n) if n == "git" else (f"/bin/{n}", n))
        check, _ = check_scope({"repo": "/r"}, "/r", has_git=False)
        assert check["status"] == "fail" and "未安装 git" in check["detail"]


# ═══════════════════════════════════════════════════════════════════
# Python 解释器探测
# ═══════════════════════════════════════════════════════════════════

class TestPython:
    def test_real_interpreter_has_pytest(self):
        check, probe = check_python({})
        assert check["status"] == "ok"
        assert Path(probe["exe"]) == Path(sys.executable)
        assert probe["pytest"] and probe["version"] and probe["stdout_encoding"]
        assert "标准输出编码" in check["detail"]

    def test_explicit_interpreter(self):
        check, probe = check_python({"python_exe": sys.executable})
        assert check["status"] == "ok" and probe["exe"] == sys.executable

    def test_missing_interpreter(self, tmp_path):
        check, probe = check_python({"python_exe": str(tmp_path / "nope" / "python.exe")})
        assert check["status"] == "fail" and "无法启动" in check["detail"] and probe["error"]

    def test_banned_interpreter(self):
        prof = {"python_exe": "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
                "banned_tools": ["powershell"]}
        check, _ = check_python(prof)
        assert check["status"] == "fail" and "禁止调用" in check["detail"]

    def test_no_pytest_and_gbk_console(self, monkeypatch):
        def fake_run(cmd, **kw):
            assert cmd[1] == "-c" and "import pytest" in cmd[2]
            return 0, '{"version": "3.8.10", "stdout_encoding": "cp936", "utf8_mode": 0, "pytest": null}', ""

        monkeypatch.setattr(preflight, "_run", fake_run)
        check, probe = check_python({"python_exe": "py.exe"})
        assert check["status"] == "fail" and "未安装 pytest" in check["detail"]
        assert probe["stdout_encoding"] == "cp936"
        monkeypatch.setattr(preflight, "_run", lambda cmd, **kw: (
            0, '{"version": "3.8.10", "stdout_encoding": "cp936", "utf8_mode": 0, "pytest": "7.0.1"}', ""))
        check, _ = check_python({"python_exe": "py.exe"})
        assert check["status"] == "ok" and "GBK" in check["detail"] and "中文 Windows 代码页" in check["detail"]

    def test_probe_output_garbage(self, monkeypatch):
        monkeypatch.setattr(preflight, "_run", lambda cmd, **kw: (0, "not json at all", ""))
        check, _ = check_python({})
        assert check["status"] == "fail"  # 解析不出 pytest 版本 → 当作未安装，不假装就绪


# ═══════════════════════════════════════════════════════════════════
# 编码抽样
# ═══════════════════════════════════════════════════════════════════

class TestSurvey:
    def test_utf8_project(self, tmp_path):
        (tmp_path / "a.py").write_text("x = '中文'\n", encoding="utf-8")
        (tmp_path / "b.md").write_text("# 标题\n", encoding="utf-8")
        s = survey_encodings(tmp_path)
        assert (s["encoding"], s["newline"], s["scanned"]) == ("utf-8", "lf", 2)
        assert s["examples"]["utf-8"] == ["a.py", "b.md"]

    def test_ascii_only(self, tmp_path):
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        s = survey_encodings(tmp_path)
        assert s["encoding"] == "ascii" and s["by_encoding"] == {"ascii": 1}

    def test_gbk_project_with_crlf(self, tmp_path):
        (tmp_path / "run.bat").write_bytes("echo 你好\r\n".encode("gbk"))
        (tmp_path / "cfg.ini").write_bytes("名称=值\r\n".encode("gbk"))
        (tmp_path / "ascii.py").write_bytes(b"x = 1\r\n")
        s = survey_encodings(tmp_path)
        assert s["encoding"] == "gbk" and s["by_encoding"] == {"gbk": 2, "ascii": 1}
        assert s["newline"] == "crlf"
        # 行尾统计所有文本文件：老文件 CRLF、新脚本 LF 并存 → mixed
        (tmp_path / "new.py").write_bytes(b"y = 1\n")
        assert survey_encodings(tmp_path)["newline"] == "mixed"

    def test_mixed_family(self, tmp_path):
        (tmp_path / "a.py").write_text("中文\n".encode("utf-8").decode("utf-8"), encoding="utf-8")
        (tmp_path / "b.bat").write_bytes("中文\r\n".encode("gbk"))
        s = survey_encodings(tmp_path)
        assert s["encoding"] == "mixed"
        assert s["by_encoding"] == {"utf-8": 1, "gbk": 1}

    def test_gb18030_and_cp936_named_precisely(self, tmp_path):
        gbk18030 = tmp_path / "g"
        gbk18030.mkdir()
        (gbk18030 / "a.txt").write_bytes("表情😀".encode("gb18030"))
        assert survey_encodings(gbk18030)["encoding"] == "gb18030"
        cp936 = tmp_path / "c"
        cp936.mkdir()
        (cp936 / "b.ini").write_bytes("价格=100".encode("gbk") + b"\x80")
        assert survey_encodings(cp936)["encoding"] == "cp936"  # 单字节 € 不被误判成 GBK 或未知

    def test_skips_junk_dirs_and_undecodable_listed(self, tmp_path):
        (tmp_path / ".venv" / "deep").mkdir(parents=True)
        (tmp_path / ".venv" / "deep" / "x.py").write_text("中文\n", encoding="utf-8")
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / "y.js").write_text("// 中文\n", encoding="utf-8")
        (tmp_path / "weird.properties").write_bytes(b"\x81\x30\x81\xff=x")
        (tmp_path / "big.log.json").write_text("x" * (600 * 1024), encoding="utf-8")
        s = survey_encodings(tmp_path)
        assert s["scanned"] == 1 and s["undecodable"] == ["weird.properties"]
        assert s["encoding"] is None

    def test_cap_and_priority(self, tmp_path):
        (tmp_path / "deep" / "deeper").mkdir(parents=True)
        for i in range(10):
            (tmp_path / f"note{i}.md").write_text("中文\n", encoding="utf-8")          # 第二梯队
            (tmp_path / "deep" / f"t{i}.py").write_text("中文\n", encoding="utf-8")     # 深层第一梯队
            (tmp_path / f"code{i}.py").write_bytes("中文\n".encode("gbk"))             # 浅层第一梯队
        s = survey_encodings(tmp_path, max_files=10)
        # 名额优先给源码 / 配置、由浅入深：GBK 的 code*.py 全部入选
        assert s["scanned"] == 10 and s["by_encoding"] == {"gbk": 10}

    def test_missing_root(self):
        assert survey_encodings(None) == {"scanned": 0, "encoding": None, "newline": None,
                                          "by_encoding": {}, "examples": {}, "undecodable": [],
                                          "newlines": {}}


# ═══════════════════════════════════════════════════════════════════
# 平台 / 模式 / 编码检查
# ═══════════════════════════════════════════════════════════════════

class TestChecks:
    def test_platform(self):
        ok = check_platform({"platform": LOCAL, "access": "local"}, HOST)
        assert ok["status"] == "ok" and "本机执行" in ok["detail"]
        remote = check_platform({"platform": "windows", "access": "ssh"}, HOST)
        assert remote["status"] == "warn" and "远端" in remote["detail"]
        bad = check_platform({"platform": OTHER, "access": "local"}, HOST)
        assert bad["status"] == "fail" and "矛盾" in bad["detail"]
        assert check_platform({"platform": ""}, HOST)["status"] == "warn"
        assert check_platform({"platform": "unknown"}, HOST)["status"] == "warn"

    def test_mode(self):
        assert check_mode({}, has_code=False, stack=[])[0]["status"] == "skip"
        assert check_mode({}, has_code=True, stack=[])[0]["status"] == "ok"
        remote = check_mode({"platform": OTHER}, has_code=True, stack=[])[0]
        assert remote["status"] == "warn" and "不自动执行" in remote["detail"]
        svc = check_mode({"platform": LOCAL, "service_type": "tomcat"}, has_code=True, stack=[])[0]
        assert svc["status"] == "warn" and "base_url" in svc["detail"]

    def test_encoding_checks(self):
        gbk = {"scanned": 3, "encoding": "gbk", "by_encoding": {"gbk": 3}, "newline": "crlf"}
        checks = check_encoding({"platform": "windows"}, gbk, remote=False)
        status, detail = _status(checks, "encoding.project")
        assert status == "ok" and "GBK" in detail and "禁止另存为 UTF-8" in detail
        # 档案声明与探测不一致 → 警告
        checks = check_encoding({"encoding": "utf-8"}, gbk, remote=False)
        assert _status(checks, "encoding.project")[0] == "warn"
        # GBK 与 cp936 同族，不算不一致
        checks = check_encoding({"encoding": "cp936"}, gbk, remote=False)
        assert _status(checks, "encoding.project")[0] == "ok"
        mixed = {"scanned": 2, "encoding": "mixed", "by_encoding": {"utf-8": 1, "gbk": 1}}
        checks = check_encoding({}, mixed, remote=False)
        assert _status(checks, "encoding.project")[0] == "warn" and "并存" in _status(checks, "encoding.project")[1]
        checks = check_encoding({}, {"scanned": 0}, remote=True)
        assert _status(checks, "encoding.project")[0] == "skip"
        assert _status(checks, "encoding.target")[0] == "unknown" and "目标机" in _status(checks, "encoding.target")[1]
        checks = check_encoding({}, {"scanned": 1, "encoding": "utf-8", "undecodable": ["a.dat", "b.dat"],
                                     "newline": "mixed"}, remote=False)
        assert _status(checks, "encoding.undecodable")[0] == "warn"
        assert _status(checks, "encoding.newline")[0] == "warn"
        assert not any(c["id"] == "encoding.target" for c in checks)

    def test_prohibitions(self):
        checks = check_prohibitions(
            {"platform": "windows", "toolchain": ["pwsh"], "banned_tools": ["pwsh"]}, MODE_LOCAL_PYTEST
        )
        assert _status(checks, "ban.conflict")[0] == "fail" and "pwsh" in _status(checks, "ban.conflict")[1]
        checks = check_prohibitions({"platform": "windows", "banned_tools": ["powershell"]}, MODE_LOCAL_PYTEST)
        assert _status(checks, "ban.tools")[0] == "ok" and "powershell" in _status(checks, "ban.tools")[1]
        assert not any(c["id"] == "ban.convention" for c in checks)
        checks = check_prohibitions({"platform": "windows"}, MODE_LOCAL_PYTEST)
        assert _status(checks, "ban.convention")[0] == "ok" and "PowerShell" in _status(checks, "ban.convention")[1]
        checks = check_prohibitions({"platform": "windows", "prohibitions": ["禁止使用 PowerShell"]},
                                    MODE_LOCAL_PYTEST)
        assert not any(c["id"] == "ban.convention" for c in checks)
        assert check_prohibitions({"platform": "linux"}, MODE_LOCAL_PYTEST) == []


# ═══════════════════════════════════════════════════════════════════
# 变更范围
# ═══════════════════════════════════════════════════════════════════

class TestScope:
    def test_no_repo(self):
        assert check_scope({}, "", has_git=True)[0]["status"] == "skip"
        assert check_scope({}, str(Path("/nope/x")), has_git=True)[0]["status"] == "skip"
        declared = check_scope({"repo": "/nope/x"}, "", has_git=True)[0]
        assert declared["status"] == "fail" and "不存在" in declared["detail"]

    def test_not_a_git_repo(self, tmp_path):
        (tmp_path / "a.txt").write_text("x", encoding="utf-8")
        auto = check_scope({}, str(tmp_path), has_git=True)[0]
        assert auto["status"] == "skip" and "不是 git 仓库" in auto["detail"]
        explicit = check_scope({"repo": str(tmp_path)}, "", has_git=True)[0]
        assert explicit["status"] == "fail"

    def test_dirty_worktree_without_base(self, make_git_repo):
        repo = make_git_repo({"a.py": b"x = 1\n", "中文.txt": "中文\n".encode("utf-8")})
        repo.write("a.py", b"x = 2\n")
        (repo.root / "new.py").write_text("y\n", encoding="utf-8")
        check, det = check_scope({"repo": str(repo.root)}, "", has_git=True)
        assert check["status"] == "ok" and det["head"] and "未提交" in det["note"]
        assert det["changed_count"] == 2 and det["changed_files"][0] == "a.py"  # 首行前导空格不被吃掉

    def test_clean_without_base_warns(self, make_git_repo):
        repo = make_git_repo({"a.py": b"x = 1\n"})
        check, det = check_scope({}, str(repo.root), has_git=True)
        assert check["status"] == "warn" and det["changed_files"] == [] and "基线" in check["hint"]

    def test_commit_range_and_chinese_paths(self, make_git_repo):
        repo = make_git_repo({"keep.py": b"k = 1\n", "old.py": b"o = 1\n"})
        repo.write("old.py", b"o = 2\n")
        repo.write("订单/中文.py", "print('中文')\n".encode("utf-8"))
        repo.git("add", "-A")
        repo.git("commit", "-q", "-m", "upgrade")
        check, det = check_scope({"repo": str(repo.root), "base_ref": "HEAD~1"}, "", has_git=True)
        assert check["status"] == "ok" and det["changed_count"] == 2
        assert sorted(det["changed_files"]) == sorted(["old.py", "订单/中文.py"])  # 中文路径不被转义
        assert det["base"] and det["branch"]
        # paths 限定
        check, det = check_scope({"repo": str(repo.root), "base_ref": "HEAD~1", "paths": ["old.py"]},
                                 "", has_git=True)
        assert det["changed_files"] == ["old.py"]
        # 基线无效 / 范围内无改动
        check, _ = check_scope({"repo": str(repo.root), "base_ref": "no-such-ref"}, "", has_git=True)
        assert check["status"] == "fail" and "无法解析" in check["detail"]
        check, _ = check_scope({"repo": str(repo.root), "base_ref": "HEAD"}, "", has_git=True)
        assert check["status"] == "warn" and "没有改动" in check["detail"]


# ═══════════════════════════════════════════════════════════════════
# 可达性
# ═══════════════════════════════════════════════════════════════════

class TestReach:
    def test_tcp(self):
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            assert tcp_reachable("127.0.0.1", port, timeout=2)[0] is True
        assert tcp_reachable("127.0.0.1", port, timeout=0.3)[0] is False  # 已关闭
        assert tcp_reachable("no-such-host.invalid", 80, timeout=0.5)[0] is False

    def test_http(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/ok" else 503)
                self.end_headers()

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{srv.server_port}"
            assert http_reachable(base + "/ok", timeout=3)[0] is True
            assert http_reachable(base + "/down", timeout=3) == (False, "HTTP 503")
            assert http_reachable("http://127.0.0.1:1/x", timeout=1)[0] is False
        finally:
            srv.shutdown()

    def test_check_reachability(self):
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(8)

            def drain() -> None:
                # 后台 accept 后立刻关闭：保证多次探测都能连上，不依赖 backlog 大小
                while True:
                    try:
                        conn, _ = srv.accept()
                    except OSError:
                        return
                    conn.close()

            threading.Thread(target=drain, daemon=True).start()
            port = srv.getsockname()[1]
            # 库的端口显式写成临时端口：不依赖本机有没有跑 MySQL（测试要与机器状态无关）
            prof = {
                "components": [{"name": "订单服务", "base_url": f"http://127.0.0.1:{port}/order",
                                "health_url": f"http://127.0.0.1:{port}/order/health"}],
                "databases": [{"name": "order_test", "kind": "mysql", "host": "127.0.0.1", "port": port},
                              {"name": "只写了地址", "host": "127.0.0.1", "kind": "自定义"}],
            }
            open_checks = check_reachability(prof, timeout=1)
        # 同组件两个 URL 合并成一条；没写端口又不是已知类型的库跳过
        assert [c["id"] for c in open_checks] == ["reach.订单服务", "reach.order_test"]
        # 端口通、但健康检查地址不响应 HTTP → 组件记警告；只探端口的库可连接
        assert _status(open_checks, "reach.订单服务")[0] == "warn"
        assert "健康检查" in _status(open_checks, "reach.订单服务")[1]
        assert _status(open_checks, "reach.order_test")[0] == "ok"
        # 端口关闭后 → 连接失败只警告，不阻断
        closed = check_reachability(prof, timeout=0.5)
        assert all(c["status"] == "warn" and "连接失败" in c["detail"] for c in closed)

    def test_db_default_port_by_kind(self, monkeypatch):
        seen: list[tuple[str, int]] = []

        def fake_tcp(host, port, *, timeout=0.0):
            seen.append((host, port))
            return True, ""

        monkeypatch.setattr(preflight, "tcp_reachable", fake_tcp)
        check_reachability({"databases": [{"kind": "postgresql", "host": "db"}, {"kind": "oracle", "host": "db"},
                                           {"kind": "未知", "host": "db"}]}, timeout=0)
        assert seen == [("db", 5432), ("db", 1521)]  # 未知类型且没写端口：不猜
        assert check_reachability({"components": [{"name": "x"}]}, timeout=0) == []
        assert check_reachability({}, timeout=0) == []

    def test_reachability_ok_with_health(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_port}"
            checks = check_reachability({"components": [{"name": "svc", "base_url": url}]}, timeout=2)
            assert _status(checks, "reach.svc")[0] == "ok" and "可连接" in _status(checks, "reach.svc")[1]
        finally:
            srv.shutdown()


# ═══════════════════════════════════════════════════════════════════
# 汇总
# ═══════════════════════════════════════════════════════════════════

class TestRunPreflight:
    def _report(self, make_git_repo, monkeypatch, prof_extra=None, present=None, **kw):
        repo = make_git_repo({"app.py": b"def add(a, b):\n    return a + b\n"})
        repo.write("app.py", b"def add(a, b):\n    return a + b + 0\n")
        monkeypatch.setattr(preflight, "find_tool",
                            lambda n: (f"/bin/{n}", n) if present is None or n in present else (None, n))
        prof = {"platform": LOCAL, "access": "local", "change_scope": {"repo": str(repo.root)}}
        prof.update(prof_extra or {})
        req = {"project_root": str(repo.root), "existing_code_accessible": True}
        return run_preflight(prof, req, with_versions=False, **kw), prof, req

    def test_full_report_shape(self, make_git_repo, monkeypatch):
        report, prof, req = self._report(make_git_repo, monkeypatch)
        assert report["ran"] and report["ok"] is True
        assert report["counts"]["fail"] == 0 and report["mode"]["id"] == MODE_LOCAL_PYTEST
        assert report["encoding"]["effective"] == "utf-8" and report["newline"] == "lf"
        assert report["detected"]["scope"]["changed_files"] == ["app.py"]
        assert isinstance(report["detected"]["stack"], list)
        assert report["detected"]["python"]["pytest"]
        from devflow.testenv import profile_fingerprint

        assert report["fingerprint"] == profile_fingerprint(prof, req)
        ids = [c["id"] for c in report["checks"]]
        for must in ("platform.target", "mode.automation", "python.interpreter", "tool.git",
                     "encoding.project", "scope.git"):
            assert must in ids, must
        total = sum(report["counts"].values())
        assert total == len(report["checks"])
        assert report["summary"] == "环境预检通过：工具、编码、变更范围均已确认"

    def test_failures_counted_and_summary(self, make_git_repo, monkeypatch):
        report, _, _ = self._report(make_git_repo, monkeypatch,
                                   prof_extra={"toolchain": ["mysql"]}, present=set())
        assert report["ok"] is False and report["counts"]["fail"] >= 2  # git + mysql 都缺
        assert _status(report["checks"], "tool.git")[0] == "fail"
        assert _status(report["checks"], "scope.git")[0] == "fail"  # 没 git 连变更范围也解析不了
        assert "未通过" in report["summary"]

    def test_gbk_bat_project_windows(self, make_git_repo, monkeypatch):
        repo = make_git_repo({"run.bat": "echo 你好\r\n".encode("gbk"), "cfg.ini": "名称=旧值\r\n".encode("gbk")})
        monkeypatch.setattr(preflight, "find_tool", lambda n: (f"/bin/{n}", n))
        prof = {"platform": OTHER, "access": "ssh", "change_scope": {"repo": str(repo.root)}}
        report = run_preflight(prof, {"project_root": str(repo.root), "existing_code_accessible": True},
                               with_versions=False)
        assert report["mode"]["id"] == MODE_REMOTE and report["mode"]["executable"] is False
        assert report["encoding"]["effective"] == "gbk" and report["newline"] == "crlf"
        assert report["counts"]["unknown"] == 1  # 目标机编码未检查
        assert "pytest" not in str([c["id"] for c in report["checks"]])  # 远程模式不起本机解释器

    def test_requirement_only(self):
        report = run_preflight({"platform": "windows", "notes": "x"}, {"project_context": "y" * 10},
                               with_versions=False)
        assert report["mode"]["id"] == MODE_MANUAL and report["counts"]["fail"] == 0
        assert not any(c["id"].startswith("python.") for c in report["checks"])

    def test_service_mode_needs_endpoint(self, make_git_repo, monkeypatch):
        report, _, _ = self._report(make_git_repo, monkeypatch, prof_extra={"service_type": "tomcat"})
        assert report["mode"]["id"] == MODE_SERVICE_API and report["mode"]["executable"] is False
        assert _status(report["checks"], "mode.automation")[0] == "warn"

    def test_seeded_and_suggestions(self):
        from devflow import testenv
        from devflow.testenv import seed_profile

        prof = seed_profile({"project_root": "/nope", "existing_code_accessible": True})
        prof = testenv.apply_env_fields(prof, {"platform": "windows"})
        report = run_preflight(prof, {"project_root": "/nope", "existing_code_accessible": True},
                               with_versions=False)
        assert report["seeded"] == ["access", "change_scope.repo"]
        assert "no_powershell" in [s["id"] for s in report["suggestions"]]
