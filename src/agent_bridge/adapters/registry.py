"""Adapter registry: adapter name -> class, and agent id -> adapter instance.

Adding an agent normally means: write an adapter class, register it here (or reference it
as ``adapter = "package.module:ClassName"`` in the config), and add an ``[agents.<id>]``
table. The scheduler and the MCP tools never change.
"""

from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass

from ..config import AgentConfig, BridgeConfig
from ..errors import BridgeError
from .antigravity import AntigravityAdapter
from .base import BaseAgentAdapter
from .codebuddy import CodeBuddyAdapter
from .codex import CodexAdapter
from .kiro import KiroAdapter

log = logging.getLogger(__name__)

ADAPTERS: dict[str, type[BaseAgentAdapter]] = {
    CodexAdapter.adapter_name: CodexAdapter,
    KiroAdapter.adapter_name: KiroAdapter,
    AntigravityAdapter.adapter_name: AntigravityAdapter,
    CodeBuddyAdapter.adapter_name: CodeBuddyAdapter,
}


def register_adapter(name: str, cls: type[BaseAgentAdapter]) -> None:
    if not issubclass(cls, BaseAgentAdapter):
        raise TypeError(f"{cls!r} is not a BaseAgentAdapter")
    ADAPTERS[name] = cls


def load_adapter_class(name: str) -> type[BaseAgentAdapter]:
    if name in ADAPTERS:
        return ADAPTERS[name]
    if ":" in name:
        module_name, _, class_name = name.partition(":")
        try:
            module = importlib.import_module(module_name)
            cls = getattr(module, class_name)
        except (ImportError, AttributeError) as exc:
            raise BridgeError("config_error", f"cannot import adapter {name!r}: {exc}") from exc
        if not (isinstance(cls, type) and issubclass(cls, BaseAgentAdapter)):
            raise BridgeError("config_error", f"{name!r} is not a BaseAgentAdapter subclass")
        return cls
    raise BridgeError("config_error", f"unknown adapter {name!r}; known adapters: {sorted(ADAPTERS)}")


@dataclass
class AgentEntry:
    agent_id: str
    config: AgentConfig
    adapter: BaseAgentAdapter | None
    error: str | None = None


class AgentRegistry:
    def __init__(self, config: BridgeConfig) -> None:
        self.config = config
        self.entries: dict[str, AgentEntry] = {}
        for agent_id, agent_cfg in config.agents.items():
            adapter_name = agent_cfg.adapter or agent_id
            try:
                cls = load_adapter_class(adapter_name)
                self.entries[agent_id] = AgentEntry(agent_id, agent_cfg, cls(agent_id, agent_cfg, config))
            except BridgeError as exc:
                log.error("agent %s unavailable: %s", agent_id, exc.message)
                self.entries[agent_id] = AgentEntry(agent_id, agent_cfg, None, exc.message)

    def ids(self) -> list[str]:
        return list(self.entries)

    def get(self, agent_id: str) -> AgentEntry:
        entry = self.entries.get(agent_id)
        if entry is None:
            raise BridgeError("unknown_agent", f"agent {agent_id!r} is not registered; known agents: {self.ids()}")
        return entry

    def adapter_for_dispatch(self, agent_id: str) -> BaseAgentAdapter:
        entry = self.get(agent_id)
        if not entry.config.enabled:
            raise BridgeError("agent_disabled", f"agent {agent_id!r} is disabled in configuration")
        if entry.adapter is None:
            raise BridgeError("config_error", f"agent {agent_id!r} has a configuration error: {entry.error}")
        return entry.adapter
