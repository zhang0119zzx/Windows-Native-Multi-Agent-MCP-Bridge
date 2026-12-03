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

import hashlib
import os
import re
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .errors import BridgeError

PERMISSION_PROFILES: tuple[str, ...] = ("read_only", "workspace_write", "restricted_exec", "custom")
#: profiles a project or the Manager may pick as a default (custom needs per-agent args)
DEFAULT_PROFILE_CHOICES: tuple[str, ...] = ("read_only", "workspace_write", "restricted_exec")
AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
DEFAULT_MANAGER_PORT = 8765
#: model names and reasoning-effort labels are passed to a CLI as one argv element; no shell syntax
MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,199}$")
EFFORT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,19}$")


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
    #: how hard the worker's model may think; accepted values depend on the adapter
    #: (see BaseAgentAdapter.effort_values). None = let the CLI use its own default.
    reasoning_effort: str | None = None
    #: explicit context window in tokens; only adapters that can pass one accept it
    #: (see BaseAgentAdapter.context_window_range). None = CLI default.
    context_window: int | None = Field(None, ge=1000, le=10_000_000)
    extra_args: list[str] = Field(default_factory=list)
    permission_args: dict[str, list[str]] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("reasoning_effort")
    @classmethod
    def _effort(cls, value: str | None) -> str | None:
        if value is not None and not EFFORT_NAME_RE.match(value):
            raise ValueError(f"reasoning_effort {value!r} must be a lowercase label such as low / medium / high")
        return value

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


class ManagerSettings(_Strict):
    """AgentBridge Manager (local web UI). It always listens on 127.0.0.1 only."""

    port: int = Field(DEFAULT_MANAGER_PORT, ge=1024, le=65535)


DelegationPolicy = Literal["adaptive", "solo", "economy", "speed", "quality"]
DELEGATION_POLICIES = ("adaptive", "solo", "economy", "speed", "quality")


class ProjectConfig(_Strict):
    """A repository whose MCP registration passes ``--project <id>``.

    The MCP server started for it only dispatches to ``workers`` and uses
    ``default_permission_profile`` when a task does not name a profile. Agent IDs that are not
    configured are reported as warnings, not load errors, so removing an agent by hand does not
    stop every MCP server from starting."""

    path: str = Field(min_length=1)
    name: str | None = Field(None, max_length=100)
    supervisor: str | None = None
    workers: list[str] = Field(default_factory=list, max_length=64)
    default_permission_profile: str | None = None
    delegation_policy: DelegationPolicy = "adaptive"

    @field_validator("supervisor")
    @classmethod
    def _supervisor_id(cls, value: str | None) -> str | None:
        if value is not None and not AGENT_ID_RE.match(value):
            raise ValueError(f"invalid supervisor agent id {value!r}")
        return value

    @field_validator("workers")
    @classmethod
    def _worker_ids(cls, value: list[str]) -> list[str]:
        for agent_id in value:
            if not AGENT_ID_RE.match(agent_id):
                raise ValueError(f"invalid worker agent id {agent_id!r}")
        if len(set(value)) != len(value):
            raise ValueError("workers contains duplicates")
        return value

    @field_validator("default_permission_profile")
    @classmethod
    def _profile(cls, value: str | None) -> str | None:
        if value is not None and value not in DEFAULT_PROFILE_CHOICES:
            raise ValueError(f"default_permission_profile must be one of {DEFAULT_PROFILE_CHOICES}")
        return value

    @model_validator(mode="after")
    def _not_self(self) -> ProjectConfig:
        if self.supervisor and self.supervisor in self.workers:
            raise ValueError(f"supervisor {self.supervisor!r} cannot also be a worker of the same project")
        return self

    @property
    def display_name(self) -> str:
        return self.name or Path(self.path).name or self.path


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
    manager: ManagerSettings = Field(default_factory=ManagerSettings)
    projects: dict[str, ProjectConfig] = Field(default_factory=dict)

    # Filled by load_config, not read from TOML.
    source_path: str | None = None
    data_dir: str = ""
    #: short SHA-256 of the config file bytes (None = built-in defaults); lets the Manager tell
    #: which running MCP server instances still use an older version of the file
    config_digest: str | None = None

    @field_validator("agents")
    @classmethod
    def _agent_ids(cls, value: dict[str, AgentConfig]) -> dict[str, AgentConfig]:
        for agent_id in value:
            if not AGENT_ID_RE.match(agent_id):
                raise ValueError(
                    f"invalid agent id {agent_id!r}: use 1-32 chars of a-z, 0-9, '-' or '_'"
                )
        return value

    @field_validator("projects")
    @classmethod
    def _project_ids(cls, value: dict[str, ProjectConfig]) -> dict[str, ProjectConfig]:
        for project_id in value:
            if not PROJECT_ID_RE.match(project_id):
                raise ValueError(
                    f"invalid project id {project_id!r}: use 1-64 chars of a-z, 0-9, '-' or '_'"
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


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def parse_config_text(text: str, origin: str = "defaults") -> BridgeConfig:
    """Validate TOML text exactly like the MCP server does (no path resolution).

    Used by load_config and by the Manager to check an edit before it is written."""
    try:
        raw: dict[str, Any] = tomllib.loads(text) if text else {}
    except tomllib.TOMLDecodeError as exc:
        raise BridgeError("config_error", f"invalid TOML in {origin}: {exc}") from exc

    bridge_raw = raw.get("bridge", {})
    if isinstance(bridge_raw, dict) and "supervisor" in bridge_raw:
        raise BridgeError(
            "config_error",
            "[bridge].supervisor is not supported: pass --supervisor <agent_id> when starting "
            "the MCP server (or set AGENT_BRIDGE_SUPERVISOR) so each supervisor client "
            "declares its own identity",
        )

    try:
        return BridgeConfig.model_validate(raw)
    except ValidationError as exc:
        raise BridgeError("config_error", f"invalid configuration ({origin}): {exc}") from exc


def resolve_data_dir(config: BridgeConfig, data_dir: str | None) -> tuple[str, str]:
    """Return (absolute data dir, source) where source is cli / env / config / default."""
    if data_dir:
        value, source = data_dir, "cli"
    elif os.environ.get("AGENT_BRIDGE_DATA_DIR"):
        value, source = os.environ["AGENT_BRIDGE_DATA_DIR"], "env"
    elif config.bridge.data_dir:
        value, source = config.bridge.data_dir, "config"
    else:
        value, source = str(default_base_dir()), "default"
    return str(Path(value).expanduser().resolve()), source


def load_config(config_path: str | Path | None = None, data_dir: str | None = None) -> BridgeConfig:
    """Load and validate configuration. Raises BridgeError(config_error) on problems."""
    path = resolve_config_path(str(config_path) if config_path else None)
    data = b""
    if path is not None:
        if not path.is_file():
            raise BridgeError("config_error", f"config file not found: {path}")
        data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BridgeError("config_error", f"invalid TOML in {path}: {exc}") from exc

    config = parse_config_text(text, str(path) if path else "defaults")
    config.data_dir, _ = resolve_data_dir(config, data_dir)
    config.source_path = str(path.resolve()) if path else None
    config.config_digest = digest_bytes(data) if path else None
    return config
