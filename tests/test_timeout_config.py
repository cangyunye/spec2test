"""Archify 渲染超时配置接线测试（LLM 超时随供应商链一并删除）。"""
from __future__ import annotations

from devflow.config import settings
from devflow.providers.archify import ArchifyProvider


class TestArchifyTimeoutFromSettings:
    def test_default_reads_settings(self, monkeypatch):
        monkeypatch.setattr(settings, "ARCHIFY_TIMEOUT_SEC", 300)
        assert ArchifyProvider().timeout_sec == 300

    def test_zero_means_none(self, monkeypatch):
        monkeypatch.setattr(settings, "ARCHIFY_TIMEOUT_SEC", 0)
        assert ArchifyProvider().timeout_sec is None

    def test_explicit_param_wins(self, monkeypatch):
        monkeypatch.setattr(settings, "ARCHIFY_TIMEOUT_SEC", 0)
        assert ArchifyProvider(timeout_sec=30).timeout_sec == 30
