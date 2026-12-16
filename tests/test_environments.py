"""全局部署环境文档库 + 独立代码仓库库 + 会话绑定（环境 + 多仓库 + 显式分支）测试。"""
from __future__ import annotations

import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from devflow import environments
from devflow.code_repos import get_repo, materialize_repo_source, save_repo
from devflow.env_binding import build_binding_patch, environment_handoff, resolve_binding
from devflow.nodes.provider_nodes import make_test_gen_node
from devflow.providers import MockCodeEdit, MockCodeGraphRender, MockCodeSearch, MockTestGen, Providers
from devflow.providers.base import TestGenProvider
from devflow.schemas import empty_requirement
from web.server import app


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True, capture_output=True, text=True,
    )
    return proc.stdout.strip()


def _make_git_repo(path: Path, branch: str = "develop") -> Path:
    if not (path / ".git").exists():
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "-C", str(path), "init"], check=True, capture_output=True)
        _git(path, "checkout", "-b", branch)
        (path / "app.py").write_text("print('ok')\n", encoding="utf-8")
        _git(path, "add", "app.py")
        _git(path, "commit", "-m", "init")
    return path


@pytest.fixture(autouse=True)
def _isolated_lib_roots(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVFLOW_ENVIRONMENTS_ROOT", str(tmp_path / "envs"))
    monkeypatch.setenv("DEVFLOW_REPOS_ROOT", str(tmp_path / "repos"))
    monkeypatch.setenv("DEVFLOW_ENVIRONMENTS_ROOT", str(tmp_path / "envs"))
    monkeypatch.setenv("DEVFLOW_REPOS_ROOT", str(tmp_path / "repos"))


# ═══════════════════════════════════════════════════════════════════
# 环境文档库 + 自然语言规范化
# ═══════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_environment_normalize_fallback_wraps_natural_language(tmp_path):
    text = "有一台 Windows 测试机 192.168.1.20，ssh 端口 22 用户 tester；Web 测试地址 http://192.168.1.20:8080/order；MySQL 数据库 10.0.0.5:3306"
    content, ai_norm = await environments.normalize_environment_text(text, env_id="qa-win", name="订单测试环境")
    assert content.startswith("---\n")
    assert "name: 订单测试环境" in content
    assert "kind: test" in content
    assert "windows" in content and "ssh" in content and "web" in content and "database" in content
    assert "192.168.1.20" in content  # 原文事实保留，不编造不丢失
    assert ai_norm is False


@pytest.mark.asyncio
async def test_environment_normalize_uses_agent_output_when_available(monkeypatch):
    async def fake_invoke_text(system_prompt, user_prompt, **kw):
        return (
            "```markdown\n---\nname: 订单测试环境\nkind: test\nplatforms: [windows]\n"
            "services: [ssh, web]\napps: [order-web]\n---\n\n# 环境说明\n\n"
            "## 服务连接\n- SSH 192.168.1.20:22\n```"
        )

    monkeypatch.setattr("devflow.llm_client.invoke_text", fake_invoke_text)
    content, ai_norm = await environments.normalize_environment_text("原始描述", env_id="qa", name="x")
    assert ai_norm is True
    assert "apps:" in content and "order-web" in content
    assert "```" not in content  # 围栏已剥掉


def test_environment_library_crud_and_raw_save_wrap():
    rec = environments.save_environment("qa-win", "Windows 测试机 ssh 192.168.1.20", name="订单测试环境")
    assert rec["id"] == "qa-win" and rec["name"] == "订单测试环境"
    assert rec["raw"].startswith("---\n")
    listed = environments.list_environments()
    assert [x["id"] for x in listed] == ["qa-win"]
    got = environments.get_environment("qa-win")
    assert got and "ssh 192.168.1.20" in got["body"]
    assert environments.delete_environment("qa-win") is True
    assert environments.get_environment("qa-win") is None
    assert environments.delete_environment("qa-win") is False


# ═══════════════════════════════════════════════════════════════════
# 代码仓库库 + 绑定（显式分支）
# ═══════════════════════════════════════════════════════════════════

def test_repo_crud_and_local_non_git_binding(tmp_path):
    repo_dir = tmp_path / "order-web"
    repo_dir.mkdir()
    save_repo("order-web", name="订单前端", local_path=str(repo_dir), apps=["order-web"])
    rec = get_repo("order-web")
    assert rec and rec["name"] == "订单前端" and rec["local_path"] == str(repo_dir)
    res = resolve_binding(code_repos=[{"repo_id": "order-web", "source": "local", "branch": ""}])
    b = res["code_repos"][0]
    assert b["root"] == str(repo_dir.resolve()) and b["readonly"] is False and b["error"] == ""
    patch = build_binding_patch(res, {"project_context": "x"})
    assert patch["requirement"]["project_root"] == str(repo_dir.resolve())
    assert patch["requirement"]["existing_code_accessible"] is True

    # 非 Git 目录不允许填 branch
    with pytest.raises(ValueError, match="不是 Git 仓库"):
        resolve_binding(code_repos=[{"repo_id": "order-web", "source": "local", "branch": "main"}])


def test_local_git_repo_branch_must_be_explicit_and_match(tmp_path):
    repo_dir = _make_git_repo(tmp_path / "git-local", branch="release/2.3")
    save_repo("local-git", local_path=str(repo_dir))
    with pytest.raises(ValueError, match="必须显式指定 branch"):
        resolve_binding(code_repos=[{"repo_id": "local-git", "source": "local", "branch": ""}])
    with pytest.raises(ValueError, match="不一致"):
        resolve_binding(code_repos=[{"repo_id": "local-git", "source": "local", "branch": "main"}])
    res = resolve_binding(code_repos=[{"repo_id": "local-git", "source": "local", "branch": "release/2.3"}])
    assert res["code_repos"][0]["root"] == str(repo_dir.resolve())


def test_git_source_requires_branch_and_materializes_cache(tmp_path):
    upstream = _make_git_repo(tmp_path / "upstream", branch="develop")
    save_repo("remote-app", name="远端应用", git_url=str(upstream))
    with pytest.raises(ValueError, match="必须显式指定 branch"):
        resolve_binding(code_repos=[{"repo_id": "remote-app", "source": "git", "branch": ""}])
    res = resolve_binding(code_repos=[{"repo_id": "remote-app", "source": "git", "branch": "develop"}])
    b = res["code_repos"][0]
    assert b["error"] == "" and b["root"] and Path(b["root"], "app.py").is_file()
    assert b["readonly"] is True and b["branch"] == "develop"
    # 拉取失败记录 error，不伪装成功
    save_repo("bad-remote", git_url=str(tmp_path / "not-a-repo"))
    b2 = materialize_repo_source(get_repo("bad-remote"), source="git", branch="main", git_timeout=10)
    assert b2["root"] == "" and b2["error"]


def test_repo_save_requires_local_or_git():
    with pytest.raises(ValueError, match="至少需要提供"):
        save_repo("empty")


# ═══════════════════════════════════════════════════════════════════
# Handoff 注入 + Web API / 会话绑定
# ═══════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_environment_handoff_injected_into_test_gen(tmp_path):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    save_repo("order-web", local_path=str(repo_dir))
    env = environments.save_environment("qa", "Windows 测试机 ssh 10.0.0.1，进程 order-web 启动方式见文档", name="QA")
    res = resolve_binding(environment_id="qa", code_repos=[{"repo_id": "order-web", "source": "local"}])
    state = {
        "requirement": {**empty_requirement(), "target_modules": ["order"], "existing_code_accessible": False},
        "environment_id": "qa",
        "environment_doc": env["raw"],
        "code_repos": res["code_repos"],
        "agent_session": {},
        "retry_count": {},
        "dead_letters": [],
        "current_stage": "test",
    }
    handoff = environment_handoff(state)
    assert "部署环境文档" in handoff and "进程 order-web" in handoff
    assert "order-web" in handoff and str(repo_dir.resolve()) in handoff

    captured: dict[str, Any] = {}

    class Capture(TestGenProvider):
        name = "capture"

        async def generate(self, project_root, target_symbols, **kw):
            captured.update(kw)
            return {"session_id": "s", "test_cases": [], "run": {"passed": 0, "failed": 0, "skipped": 0},
                    "target_symbols": target_symbols}

    p = Providers(code_search=MockCodeSearch(), graph_render=MockCodeGraphRender(),
                  code_edit=MockCodeEdit(), test_gen=Capture())
    out = await make_test_gen_node(p).async_version(state)
    assert out.get("last_error") is None
    assert "部署环境文档" in captured["handoff"]
    assert "Windows 测试机 ssh 10.0.0.1" in captured["handoff"]


def test_web_env_repo_apis_and_session_binding(tmp_path):
    repo_dir = tmp_path / "local-app"
    repo_dir.mkdir()
    with TestClient(app) as client:
        # 环境：直接保存自然语言 → 自动规范化补头部
        r = client.post("/api/environments", json={
            "id": "qa-win", "name": "订单测试环境",
            "text": "Windows 测试机 192.168.1.20，ssh 端口 22，用户 tester；Web http://192.168.1.20:8080/order；MySQL 数据库 test",
        })
        assert r.status_code == 200, r.text
        assert r.json()["raw"].startswith("---\n") and "Windows 测试机" in r.json()["body"]
        lst = client.get("/api/environments").json()
        assert [e["id"] for e in lst["environments"]] == ["qa-win"]
        assert "Windows" in client.get("/api/environments/qa-win").json()["raw"]

        # 仓库 + 会话创建时绑定（环境 + 代码仓库）
        assert client.post("/api/repos", json={
            "id": "order-web", "name": "订单前端", "local_path": str(repo_dir),
        }).status_code == 200
        tid = f"w-env-{uuid.uuid4().hex[:8]}"
        r2 = client.post("/api/sessions", json={
            "thread_id": tid,
            "environment_id": "qa-win",
            "code_repos": [{"repo_id": "order-web", "source": "local", "branch": ""}],
        })
        assert r2.status_code == 200, r2.text
        vals = client.get(f"/api/sessions/{tid}").json()["values"]
        assert vals["environment_id"] == "qa-win"
        assert "Windows 测试机 192.168.1.20" in vals["environment_doc"]
        assert vals["code_repos"][0]["root"] == str(repo_dir.resolve())
        assert vals["requirement"]["project_root"] == str(repo_dir.resolve())

        # 已有会话切换绑定；非 Git 本地仓填分支 → 400
        bad = client.post(f"/api/sessions/{tid}/environment", json={
            "environment_id": "qa-win",
            "code_repos": [{"repo_id": "order-web", "source": "local", "branch": "main"}],
        })
        assert bad.status_code == 400 and "不是 Git 仓库" in bad.json()["detail"]
        ok = client.post(f"/api/sessions/{tid}/environment", json={
            "environment_id": "", "code_repos": [{"repo_id": "order-web", "source": "local", "branch": ""}],
        })
        assert ok.status_code == 200 and ok.json()["environment_id"] == ""
        vals = client.get(f"/api/sessions/{tid}").json()["values"]
        assert vals["environment_id"] == "" and vals["environment_doc"] == ""

        # 未知环境/仓库 / 非法 id 校验
        assert client.post("/api/sessions", json={
            "thread_id": f"w-env-bad-{uuid.uuid4().hex[:6]}", "environment_id": "nope",
        }).status_code == 400
        assert client.post("/api/repos", json={"id": "../evil", "local_path": str(repo_dir)}).status_code == 400
        assert client.delete("/api/repos/order-web").status_code == 200
        assert client.delete("/api/repos/order-web").status_code == 404


@pytest.mark.asyncio
async def test_normalize_doc_form_overrides_and_one_shot_hints(monkeypatch):
    async def fake_invoke_text(system_prompt, user_prompt, **kw):
        return (
            "---\nname: AI 猜测名\nkind: test\nplatforms: [windows]\nservices: [web]\napps: []\n---\n\n"
            "# 环境说明\n\nWeb 地址 http://192.168.1.20:8080/order\n"
        )

    monkeypatch.setattr("devflow.llm_client.invoke_text", fake_invoke_text)
    out = await environments.normalize_environment_doc(
        "Windows 测试机，用 ssh 连；Web 地址 http://192.168.1.20:8080/order",
        env_id="qa-win",
        name="表单显式名称",
        kind="dev",
        platforms=["linux"],
        services=["ssh", "web"],
        apps=["order-web"],
    )
    content = out["content"]
    # 表单显式头部优先于 AI 推断
    assert "name: 表单显式名称" in content
    assert "kind: dev" in content
    assert "linux" in content and "windows" not in content.split("---")[1]
    assert "ssh" in content.split("---")[1] and "web" in content.split("---")[1]
    assert out["ai_normalized"] is True
    # 缺口提示：选了 ssh 但正文没主机地址 / 选了 apps 但没启动指引；不阻塞
    assert any("SSH" in h for h in out["hints"])
    assert any("应用与进程" in h for h in out["hints"])
    assert len(out["hints"]) <= 4


def test_web_normalize_returns_hints_and_save_merges_form_meta(tmp_path):
    with TestClient(app) as client:
        r = client.post("/api/environments/normalize", json={
            "text": "只有一段没说地址的描述", "env_id": "x1", "name": "名称",
            "kind": "test", "platforms": ["windows"], "services": ["ssh", "web"],
            "apps": ["order-api"],
        })
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["content"].startswith("---\n")
        assert "name: 名称" in body["content"]
        assert any("SSH" in h for h in body["hints"])
        assert any("Web" in h for h in body["hints"])

        # 保存时显式表单头部覆盖内容头（用户改了表单但还没重新整理也能生效）
        s = client.post("/api/environments", json={
            "id": "x1", "name": "名称2", "kind": "dev",
            "platforms": ["linux"], "services": ["database"], "apps": [],
            "content": body["content"],
        })
        assert s.status_code == 200, s.text
        rec = s.json()
        assert rec["name"] == "名称2" and rec["kind"] == "dev"
        assert rec["platforms"] == ["linux"] and rec["services"] == ["database"]
