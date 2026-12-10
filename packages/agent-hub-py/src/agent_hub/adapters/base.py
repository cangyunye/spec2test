"""Adapter contracts shared by ACP, Pi and test fakes."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any

from ..models import AgentInfo, Enforcement, Event, ModelInfo, TurnResult
from ..permissions import PermissionPolicy, compile_mode_table

EventSink = Callable[[Event], None]


class AdapterSession(ABC):
    """One live session owned by an adapter."""

    session_id: str
    supports_hot_permission_switch: bool = False

    def __init__(self, policy: PermissionPolicy) -> None:
        self.policy = policy
        self._ask: Callable[..., Awaitable[str]] | None = None

    def set_ask(self, ask: Callable[..., Awaitable[str]]) -> None:
        self._ask = ask

    async def ask(self, kind: str, question: str, options: list[str], **extra: Any) -> str:
        if self._ask is None:
            return "deny" if kind == "permission" else ""
        return await self._ask(kind, question, options, **extra)

    @abstractmethod
    async def prompt(self, text: str, *, on_event: EventSink | None = None, timeout: float | None = None) -> TurnResult: ...

    @abstractmethod
    async def set_model(self, model: str) -> None: ...

    @abstractmethod
    async def set_mode(self, mode: str) -> None: ...

    async def set_permission_mode(self, policy: PermissionPolicy) -> None:
        raise NotImplementedError("this adapter cannot switch permission mode in place; rebuild the session")

    @abstractmethod
    async def cancel(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...


class AgentAdapter(ABC):
    name: str
    title: str

    @property
    def enforcement(self) -> dict[str, Enforcement]:
        """每个权限模式的强制级别；适配器可覆写（默认查静态表）。"""
        return compile_mode_table(self.name)

    @abstractmethod
    async def probe(self) -> AgentInfo: ...

    @abstractmethod
    async def list_models(self, *, refresh: bool = False) -> list[ModelInfo]: ...

    @abstractmethod
    async def open(
        self,
        *,
        cwd: str,
        policy: PermissionPolicy,
        model: str | None = None,
        mode: str | None = None,
        session_id: str | None = None,
        env: dict[str, str] | None = None,
    ) -> AdapterSession: ...
