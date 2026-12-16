"""devflow.providers 包入口：一套 ACP 执行实现 + Mock 兜底。

四种能力都只有一种真实实现（走 agent_hub 的 ACP 会话），制图走 Archify：

    code_search  → AgentHubSearchProvider
    graph_render → ArchifyProvider（Node/CLI 缺失时自己退回 Mermaid 文本）
    code_edit    → AgentHubEditProvider
    test_gen     → AgentHubTestProvider

`DEVFLOW_PROVIDERS=mock` 时全部换成 Mock，离线 / CI / 纯 Python 机器可用。

    from devflow.providers import Providers, get_providers
    providers: Providers = get_providers()
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .agenthub import AgentHubEditProvider, AgentHubSearchProvider, AgentHubTestProvider
from .archify import ArchifyProvider
from .base import (
    CodeEditProvider,
    CodeGraphRenderProvider,
    CodeSearchProvider,
    TestGenProvider,
)
from .mock import MockCodeEdit, MockCodeGraphRender, MockCodeSearch, MockTestGen


@dataclass
class Providers:
    """LangGraph 节点消费的 Provider 集合。"""

    code_search: CodeSearchProvider
    graph_render: CodeGraphRenderProvider
    code_edit: CodeEditProvider
    test_gen: TestGenProvider


def get_providers(*, mock: bool | None = None) -> Providers:
    """按 DEVFLOW_PROVIDERS 装配；显式 mock=True/False 优先。"""
    if mock is None:
        mock = os.getenv("DEVFLOW_PROVIDERS", "agent").strip().lower() == "mock"
    if mock:
        return Providers(
            code_search=MockCodeSearch(),
            graph_render=MockCodeGraphRender(),
            code_edit=MockCodeEdit(),
            test_gen=MockTestGen(),
        )
    return Providers(
        code_search=AgentHubSearchProvider(),
        graph_render=ArchifyProvider(),
        code_edit=AgentHubEditProvider(),
        test_gen=AgentHubTestProvider(),
    )


__all__ = ["Providers", "get_providers"]
