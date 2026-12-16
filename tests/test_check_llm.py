"""check-llm 连通性自检测试（走 Agent 会话，不再有 provider 列表）。

覆盖：
  - Agent 成功 → ok + 耗时 + 回复摘要
  - Agent 异常 → 映射错误码，不抛给调用方
运行: pytest -v tests/test_check_llm.py
"""
from __future__ import annotations

import pytest

from devflow import llm_agent
from devflow.llm_client import check_llm_all


class TestCheckLlmAll:
    @pytest.mark.asyncio
    async def test_ok_report(self, monkeypatch):
        monkeypatch.setattr(llm_agent, "complete", lambda prompt, timeout=None: "ok")

        reports = await check_llm_all()
        assert len(reports) == 1
        rep = reports[0]
        assert rep["ok"] is True
        assert rep["reply"] == "ok"
        assert rep["elapsed_ms"] >= 0
        assert rep["error_code"] is None

    @pytest.mark.asyncio
    async def test_failure_maps_error_code(self, monkeypatch):
        def _boom(prompt: str, timeout: float | None = None) -> str:
            raise ConnectionError("connection refused by upstream")

        monkeypatch.setattr(llm_agent, "complete", _boom)

        reports = await check_llm_all()
        rep = reports[0]
        assert rep["ok"] is False
        assert rep["error_code"]
        assert "connection refused" in rep["error_message"]
