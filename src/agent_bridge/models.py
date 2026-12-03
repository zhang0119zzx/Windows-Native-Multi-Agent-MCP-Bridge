"""Pydantic data models shared by the scheduler, adapters, storage and MCP tools."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


class TaskStatus(StrEnum):
    QUEUED = "queued"
    STARTING = "starting"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class FailureKind(StrEnum):
    CLI_NOT_FOUND = "cli_not_found"
    AUTH_REQUIRED = "auth_required"
    QUOTA_EXCEEDED = "quota_exceeded"
    PERMISSION_DENIED = "permission_denied"
    AGENT_ERROR = "agent_error"
    PROCESS_ERROR = "process_error"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    WORKSPACE_ERROR = "workspace_error"
    CONFIG_ERROR = "config_error"
    CAPABILITY_NOT_SUPPORTED = "capability_not_supported"
    UNKNOWN = "unknown"


WorkspaceMode = Literal["worktree", "shared"]


class TaskSpec(BaseModel):
    """Input of dispatch_task / one item of dispatch_batch."""

    agent: str = Field(description="Agent ID from list_agents")
    title: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=100_000)
    repository: str = Field(description="Absolute path of a local Git repository")
    base_ref: str = Field("HEAD", max_length=200)
    workspace_mode: WorkspaceMode = "worktree"
    allowed_paths: list[str] = Field(default_factory=list, max_length=200)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=100)
    timeout_seconds: int | None = Field(None, ge=1)
    permission_profile: str | None = None
    model: str | None = Field(None, max_length=200)
    #: per-task override of the agent's configured reasoning effort (adapter-specific values)
    reasoning_effort: str | None = Field(None, max_length=32)
    #: per-task override of the agent's configured context window, in tokens
    context_window: int | None = Field(None, ge=1000, le=10_000_000)


class AgentCapabilities(BaseModel):
    non_interactive: bool = True
    structured_output: bool = True
    session_resume: bool = False
    cancel: bool = True
    send_message: bool = False
    verified_on_this_machine: bool = False
    notes: list[str] = Field(default_factory=list)


class QuotaWindow(BaseModel):
    """One limit of an agent account, e.g. a 5-hour window or a monthly credit pool."""

    label: str
    remaining_percent: float | None = None
    #: human-readable amount when the CLI reports one, e.g. "185.1 / 500 credits"
    remaining: str | None = None
    resets_at: str | None = None


class QuotaInfo(BaseModel):
    """Remaining quota as reported by the agent CLI (never estimated by AgentBridge)."""

    supported: bool
    source: str | None = None
    windows: list[QuotaWindow] = Field(default_factory=list)
    #: True when the CLI says new requests are currently refused because of limits
    exhausted: bool | None = None
    note: str | None = None


class AgentHealth(BaseModel):
    agent: str
    adapter: str
    enabled: bool
    status: Literal["ok", "disabled", "not_installed", "auth_required", "config_error", "error"]
    available: bool
    executable: str | None = None
    entry_type: str | None = None
    version: str | None = None
    authenticated: bool | None = None
    detail: str | None = None
    quota: QuotaInfo | None = None
    checked_at: str | None = None


class AgentEvent(BaseModel):
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)


class RunOutcome(BaseModel):
    """What an adapter concluded about one worker run (before bridge-side verification)."""

    agent_status: Literal["success", "error", "cancelled", "interrupted", "unknown"]
    #: what the CLI itself declared, verbatim (e.g. "turn.completed", "SUCCESS", "runFinished:success:end_turn")
    agent_reported: str | None = None
    session_id: str | None = None
    summary: str | None = None
    error_message: str | None = None
    failure_kind: FailureKind | None = None
    exit_code: int | None = None
    usage: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)


class TaskRecord(BaseModel):
    task_id: str
    agent: str
    title: str
    prompt: str
    status: TaskStatus
    permission_profile: str
    workspace_mode: WorkspaceMode
    repository: str
    base_ref: str
    base_commit: str | None = None
    workspace: str | None = None
    branch: str | None = None
    workspace_created: bool = False
    workspace_owner: str | None = None
    allowed_paths: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    timeout_seconds: int
    model: str | None = None
    reasoning_effort: str | None = None
    context_window: int | None = None
    session_id: str | None = None
    pid: int | None = None
    pid_created: float | None = None
    owner_instance: str | None = None
    parent_task_id: str | None = None
    kind: Literal["new", "resume", "retry"] = "new"
    attempt: int = 1
    exit_code: int | None = None
    agent_status: str | None = None
    agent_reported: str | None = None
    summary: str | None = None
    error: str | None = None
    failure_kind: str | None = None
    warnings: list[str] = Field(default_factory=list)
    changed_files: list[dict[str, str]] = Field(default_factory=list)
    usage: dict[str, Any] | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str

    @property
    def is_terminal(self) -> bool:
        from .scheduler.lifecycle import TERMINAL_STATES

        return self.status in TERMINAL_STATES



class UsageMetric(BaseModel):
    """One supervisor-reported native metering value; never converted or summed across providers."""

    unit: Literal["input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens",
                  "total_tokens", "credits", "usd", "quota_percentage_points"]
    value: float = Field(ge=0, allow_inf_nan=False)
    meter: str | None = Field(None, max_length=100, description="Native credit pool or quota window, if relevant")


class WorkflowReport(BaseModel):
    """A representative end-to-end task, including failures and direct execution."""

    workflow_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    repository: str
    task_type: str = Field(min_length=1, max_length=100)
    complexity: Literal["small", "medium", "large", "unknown"] = "unknown"
    mode: Literal["solo", "delegated", "mixed"]
    result: Literal["accepted", "rejected", "abandoned"]
    elapsed_seconds: float | None = Field(None, ge=0, allow_inf_nan=False)
    first_pass_accepted: bool | None = None
    rework_count: int | None = Field(None, ge=0)
    human_interventions: int | None = Field(None, ge=0)
    supervisor_model: str | None = Field(None, max_length=200)
    supervisor_reasoning_effort: str | None = Field(None, max_length=32)
    supervisor_usage: list[UsageMetric] | None = Field(None, max_length=30)
    task_ids: list[str] = Field(default_factory=list, max_length=100)
    evidence: str | None = Field(None, max_length=1000, description="Brief acceptance evidence, not logs or source code")
