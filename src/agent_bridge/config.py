"""Configuration loading (TOML) with safe defaults.

Resolution order for the config file:
  1. ``--config`` command-line argument
  2. ``AGENT_BRIDGE_CONFIG`` environment variable
  3. ``%LOCALAPPDATA%\\AgentBridge\\agents.toml`` if it exists
  4. built-in defaults (codex, kiro, antigravity)

Resolution order for the data directory:
  1. ``--data-dir`` 2. ``AGENT_BRIDGE_DATA_DIR`` 3. ``[bridge].data_dir`` 4. ``%LOCALAPPDATA%\\AgentBridge``
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .errors import BridgeError

PERMISSION_PROFILES: tuple[str, ...] = ("read_only", "workspace_write", "restricted_exec", "custom")
AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def default_base_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "AgentBridge"
    return Path.home() / ".agent-bridge"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BridgeSettings(_Strict):
    max_concurrent_tasks: int = Field(3, ge=1, le=32)
    max_queued_tasks: int = Field(20, ge=1, le=1000)
    default_timeout_seconds: int = Field(1800, ge=10)
    max_timeout_seconds: int = Field(4 * 3600, ge=10)
    max_retries_per_task: int = Field(3, ge=0, le=20)
    health_check_timeout_seconds: float = Field(20.0, gt=0, le=300)
    summary_max_chars: int = Field(4000, ge=200, le=100_000)
    data_dir: str | None = None


class AgentConfig(_Strict):
    enabled: bool = True
    adapter: str | None = None
    executable: str | None = None
    transport: Literal["headless"] = "headless"
    max_concurrent_tasks: int = Field(1, ge=1, le=16)
    model: str | None = None
    extra_args: list[str] = Field(default_factory=list)
    permission_args: dict[str, list[str]] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("permission_args")
    @classmethod
    def _known_profiles(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        unknown = sorted(set(value) - set(PERMISSION_PROFILES))
        if unknown:
            raise ValueError(f"unknown permission profile(s) in permission_args: {unknown}")
        return value


class WorkspaceSettings(_Strict):
    mode: Literal["git_worktree"] = "git_worktree"
    auto_cleanup: bool = False
    root: str | None = None
    allowed_repository_roots: list[str] = Field(default_factory=list)


class SecuritySettings(_Strict):
    default_permission_profile: str = "read_only"
    allow_recursive_dispatch: bool = False
    allow_auto_push: bool = False
    allow_auto_merge: bool = False
    allow_dangerous_flags: bool = False
    recursion_guard_server_names: list[str] = Field(
        default_factory=lambda: ["agent-bridge", "agent_bridge", "agentbridge"]
    )

    @field_validator("default_permission_profile")
    @classmethod
    def _profile(cls, value: str) -> str:
        if value not in PERMISSION_PROFILES:
            raise ValueError(f"default_permission_profile must be one of {PERMISSION_PROFILES}")
        return value

    @field_validator("allow_auto_push", "allow_auto_merge")
    @classmethod
    def _never(cls, value: bool) -> bool:
        if value:
            raise ValueError("AgentBridge never pushes or merges; this option must stay false")
        return value


def _default_agents() -> dict[str, AgentConfig]:
    return {
        "codex": AgentConfig(adapter="codex", executable="codex"),
        "kiro": AgentConfig(adapter="kiro", executable="kiro-cli"),
        "antigravity": AgentConfig(adapter="antigravity", executable="agy"),
    }


class BridgeConfig(_Strict):
    bridge: BridgeSettings = Field(default_factory=BridgeSettings)
    agents: dict[str, AgentConfig] = Field(default_factory=_default_agents)
    workspace: WorkspaceSettings = Field(default_factory=WorkspaceSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)

    # Filled by load_config, not read from TOML.
    source_path: str | None = None
    data_dir: str = ""

    @field_validator("agents")
    @classmethod
    def _agent_ids(cls, value: dict[str, AgentConfig]) -> dict[str, AgentConfig]:
        for agent_id in value:
            if not AGENT_ID_RE.match(agent_id):
                raise ValueError(
                    f"invalid agent id {agent_id!r}: use 1-32 chars of a-z, 0-9, '-' or '_'"
                )
        return value

    # Derived paths -----------------------------------------------------
    @property
    def data_path(self) -> Path:
        return Path(self.data_dir)

    @property
    def db_path(self) -> Path:
        return self.data_path / "agent_bridge.sqlite"

    @property
    def logs_path(self) -> Path:
        return self.data_path / "logs"

    @property
    def worktrees_path(self) -> Path:
        if self.workspace.root:
            return Path(self.workspace.root)
        return self.data_path / "worktrees"


def resolve_config_path(cli_path: str | None) -> Path | None:
    if cli_path:
        return Path(cli_path)
    env = os.environ.get("AGENT_BRIDGE_CONFIG")
    if env:
        return Path(env)
    candidate = default_base_dir() / "agents.toml"
    return candidate if candidate.is_file() else None


def load_config(config_path: str | Path | None = None, data_dir: str | None = None) -> BridgeConfig:
    """Load and validate configuration. Raises BridgeError(config_error) on problems."""
    path = resolve_config_path(str(config_path) if config_path else None)
    raw: dict[str, Any] = {}
    if path is not None:
        if not path.is_file():
            raise BridgeError("config_error", f"config file not found: {path}")
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise BridgeError("config_error", f"invalid TOML in {path}: {exc}") from exc

    bridge_raw = raw.get("bridge", {})
    if isinstance(bridge_raw, dict) and "supervisor" in bridge_raw:
        raise BridgeError(
            "config_error",
            "[bridge].supervisor is not supported: pass --supervisor <agent_id> when starting "
            "the MCP server (or set AGENT_BRIDGE_SUPERVISOR) so each supervisor client "
            "declares its own identity",
        )

    try:
        config = BridgeConfig.model_validate(raw)
    except ValidationError as exc:
        raise BridgeError("config_error", f"invalid configuration ({path or 'defaults'}): {exc}") from exc

    resolved_dir = (
        data_dir
        or os.environ.get("AGENT_BRIDGE_DATA_DIR")
        or config.bridge.data_dir
        or str(default_base_dir())
    )
    config.data_dir = str(Path(resolved_dir).expanduser().resolve())
    config.source_path = str(path.resolve()) if path else None
    return config
