"""全局 pytest fixture：测试隔离（清理进程内全局单例）。"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest


DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(scope="session", autouse=True)
def _force_mock_llm_unless_live():
    """测试会话默认强制 Mock LLM：隔离网络与真实 Key（ Hermetic tests）。

    开发者 .env 里的真实 Key 不应让单测打真实 API（变慢、耗 token、依赖网络）。
    需要打真实 LLM 的用例：LLM_LIVE_TESTS=1 pytest（对应 tests/test_live_llm.py）。
    """
    if os.getenv("LLM_LIVE_TESTS"):
        yield
        return
    from devflow.config import settings

    saved = (
        list(settings.LLM_PROVIDERS),
        settings.LLM_USE_MOCK_FALLBACK,
        settings.DOC_ANALYZE_PROVIDER,
    )
    settings.LLM_PROVIDERS = []
    settings.LLM_USE_MOCK_FALLBACK = True
    # 文档分析器强制本地确定性摄入（本机可能装了 opencode/pi，auto 会真起子进程）；
    # agent 模式用例自行 monkeypatch DOC_ANALYZE_PROVIDER + devflow.doc_intake.analyze_docs
    # （摄入编排统一走 doc_intake，符号已 from-import 到该命名空间）
    settings.DOC_ANALYZE_PROVIDER = "local"
    yield
    (settings.LLM_PROVIDERS, settings.LLM_USE_MOCK_FALLBACK,
     settings.DOC_ANALYZE_PROVIDER) = saved


@pytest.fixture(autouse=True)
def _isolate_global_state(tmp_path, monkeypatch):
    """每个测试执行前后：重置全局单例，杜绝交叉污染。

    覆盖：
      - 熔断器（CircuitBreaker 默认池）
      - Token 预算
      - LLM 模型缓存（_model_cache）
      - SQLite checkpoint 路径（指到 tmp_path 下临时文件）
      - data/ 下的 dead_letter 目录（执行前清空）
    """
    # ── pre: 重置 ────────────────────────────────────────
    from devflow.resilience import (
        reset_all_default_breakers,
        reset_default_token_budget,
    )
    from devflow.llm_client import reset_model_cache

    reset_all_default_breakers()
    reset_default_token_budget()
    reset_model_cache()

    # SQLite checkpoint → 每个测试独立临时文件。
    # 注意：settings 在 import 时就读过环境变量，仅 setenv 不生效；必须同时改
    # settings 对象本身，并清掉 orchestrator 的全局连接缓存（首用后即定型），
    # 否则测试会写穿到 data/checkpoints.db，把测试线程混进真实会话列表。
    ckpt = tmp_path / "checkpoints.db"
    monkeypatch.setenv("CHECKPOINT_SQLITE_PATH", str(ckpt))
    from devflow.config import settings as _settings
    import devflow.orchestrator as _orch

    monkeypatch.setattr(_settings, "CHECKPOINT_SQLITE_PATH", ckpt)
    monkeypatch.setattr(_orch, "_conn", None)

    # 清理已有的 dead_letter（对之前的测试残留）
    dead = DATA_DIR / "dead_letter"
    if dead.exists():
        shutil.rmtree(dead, ignore_errors=True)

    yield  # 执行测试

    # ── post: 再重置一次（防止测试留脏数据给下一个用例）──────────
    reset_all_default_breakers()
    reset_default_token_budget()
    reset_model_cache()


@pytest.fixture
def make_git_repo(tmp_path):
    """造一个带初始提交的临时 git 仓库（编码守卫 / 变更范围类用例共用）。

    隔离全局与系统 git 配置（autocrlf / safe.directory 等不干扰），无 git 时跳过。
    用法：repo = make_git_repo({"a.py": b"x = 1\n"})；
          repo.root / repo.git("diff", "--name-only") / repo.write("a.py", b"...")。
    """
    import subprocess
    from types import SimpleNamespace

    if shutil.which("git") is None:
        pytest.skip("git 未安装")

    def _make(files: dict[str, bytes], *, message: str = "init") -> SimpleNamespace:
        root = tmp_path / "repo"
        root.mkdir(exist_ok=True)
        env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_AUTHOR_NAME": "devflow-test",
            "GIT_AUTHOR_EMAIL": "devflow-test@example.com",
            "GIT_COMMITTER_NAME": "devflow-test",
            "GIT_COMMITTER_EMAIL": "devflow-test@example.com",
        }

        def git(*args: str) -> str:
            proc = subprocess.run(
                ["git", "-C", str(root), "-c", "core.quotepath=false", *args],
                check=True, capture_output=True, env=env,
            )
            return proc.stdout.decode("utf-8", errors="replace")

        def write(rel: str, data: bytes) -> None:
            f = root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)

        def read(rel: str) -> bytes:
            return (root / rel).read_bytes()

        for rel, data in files.items():
            write(rel, data)
        git("init", "-q")
        git("add", "-A")
        git("commit", "-q", "-m", message)
        return SimpleNamespace(root=root, git=git, write=write, read=read)

    return _make
