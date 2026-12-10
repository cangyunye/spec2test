"""Adapter registry. Only ACP and Pi are implemented; the rest are placeholders."""

from __future__ import annotations

import os

from ..models import AgentInfo, ModelInfo
from .acp import AcpAdapter
from .base import AdapterSession, AgentAdapter
from .pi import PiAdapter

ANTHROPIC_PLACEHOLDERS = ("zcode", "oh-my-pi", "deepseek-harness")


class PlaceholderAdapter(AgentAdapter):
    def __init__(self, name: str) -> None:
        self.name = name
        self.title = name

    async def probe(self) -> AgentInfo:
        return AgentInfo(
            name=self.name,
            title=self.title,
            installed=False,
            capabilities={"implemented": False},
            notes=["placeholder: probe-only in this release"],
        )

    async def list_models(self, *, refresh: bool = False) -> list[ModelInfo]:
        del refresh
        return []

    async def open(self, **kwargs: object) -> AdapterSession:
        del kwargs
        raise NotImplementedError(f"{self.name} adapter is a placeholder in this release")


def get_adapter(name: str) -> AgentAdapter:
    key = name.lower()
    if key == "opencode":
        command = tuple(os.environ.get("AGENT_HUB_OPENCODE_CMD", "opencode acp").split())
        return AcpAdapter(command)  # type: ignore[arg-type]
    if key == "pi":
        return PiAdapter(os.environ.get("AGENT_HUB_PI_BIN", "pi"))
    if key in ANTHROPIC_PLACEHOLDERS:
        return PlaceholderAdapter(key)
    raise ValueError(f"unknown agent: {name!r}")


def known_agents() -> list[str]:
    return ["opencode", "pi", *ANTHROPIC_PLACEHOLDERS]
