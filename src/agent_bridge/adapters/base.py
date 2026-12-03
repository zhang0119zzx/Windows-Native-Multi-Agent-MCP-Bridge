"""Agent adapter abstraction.

An adapter knows one agent CLI: how to detect it, how to build its headless command line for
each permission profile, and how to turn its structured output into unified events and a
``RunOutcome``. Process management is shared (``BaseAgentAdapter.run``); an adapter for a
long-lived protocol such as ACP can override ``run`` entirely without touching the scheduler.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol

from ..config import AgentConfig, BridgeConfig
from ..errors import BridgeError
from ..models import AgentCapabilities, AgentEvent, AgentHealth, FailureKind, QuotaInfo, RunOutcome, iso, utcnow
from ..processes.windows import ManagedProcess, ResolvedExecutable, job_name_for, resolve_executable, run_simple
from ..security.permissions import redact

log = logging.getLogger(__name__)

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}$")
#: quota lookups start a protocol server (codex app-server, kiro-cli acp) and may take a while
QUOTA_TIMEOUT = 60.0


def percent(value: Any) -> float | None:
    return round(float(value), 1) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def epoch_iso(value: Any) -> str | None:
    """Unix seconds -> ISO 8601 UTC; None for missing or zero ("no reset scheduled")."""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return None
    from datetime import UTC, datetime

    return datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds")


@dataclass
class RunRequest:
    task_id: str
    agent_id: str
    prompt: str
    cwd: Path
    permission_profile: str
    model: str | None = None
    resume_session_id: str | None = None
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class CommandSpec:
    args: list[str]
    stdin: bytes | None = None
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class ParseState:
    session_id: str | None = None
    messages: list[str] = field(default_factory=list)
    final_text: str | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stderr_tail: list[str] = field(default_factory=list)
    completed: bool = False
    agent_status: str | None = None
    usage: dict[str, Any] | None = None
    unknown_types: set[str] = field(default_factory=set)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class SecurityOption:
    """A boolean adapter option the user may switch in AgentBridge Manager (Security page).

    Stored as ``[agents.<id>.options].<key>``. The Manager only writes keys that an adapter
    declares here, and asks for explicit confirmation when ``requires_confirmation`` is set."""

    key: str
    label: str
    value: bool
    default: bool
    #: False when the option changes nothing on this machine (e.g. an OS sandbox exists)
    relevant: bool
    requires_confirmation: bool
    description: str
    risk: str = ""


class EventSink(Protocol):
    async def emit(self, event: AgentEvent) -> None: ...
    async def raw(self, stream: str, line: str) -> None: ...
    async def session(self, session_id: str) -> None: ...
    async def process_started(self, pid: int, create_time: float | None) -> None: ...


_AUTH_RE = re.compile(
    r"not logged in|log ?in required|please (?:log|sign) ?in|authentication required|unauthori[sz]ed|"
    r"\b401\b|invalid api key|auth(?:entication)? (?:failed|error)|expired token|token expired|no credentials",
    re.IGNORECASE,
)
_QUOTA_RE = re.compile(
    r"usage limit|rate limit|quota|too many requests|\b429\b|insufficient credits|out of credits|"
    r"ThrottlingException|THROTTLING",
    re.IGNORECASE,
)
_PERMISSION_RE = re.compile(r"permission denied|not permitted|approval|\[denied\]|access is denied|sandbox", re.IGNORECASE)


def classify_error_text(text: str | None) -> FailureKind:
    if not text:
        return FailureKind.AGENT_ERROR
    if _AUTH_RE.search(text):
        return FailureKind.AUTH_REQUIRED
    if _QUOTA_RE.search(text):
        return FailureKind.QUOTA_EXCEEDED
    if _PERMISSION_RE.search(text):
        return FailureKind.PERMISSION_DENIED
    return FailureKind.AGENT_ERROR


def parse_json_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def clip(text: Any, limit: int = 2000) -> Any:
    if isinstance(text, str) and len(text) > limit:
        return text[:limit] + f"...[{len(text) - limit} more chars]"
    return text


def validate_session_id(session_id: str) -> str:
    if not SESSION_ID_RE.match(session_id or ""):
        raise BridgeError("invalid_session_id", f"session id has an unexpected format: {session_id!r}")
    return session_id


class BaseAgentAdapter(ABC):
    adapter_name: ClassVar[str] = ""
    default_executable: ClassVar[str] = ""
    #: profile -> CLI args; overridable per agent via [agents.<id>.permission_args]
    default_permission_args: ClassVar[dict[str, list[str]]] = {}
    #: four-layer description shown to the supervisor (prompt / cli / os / audit)
    enforcement: ClassVar[dict[str, dict[str, str]]] = {}
    #: MCP client type this agent uses when it is the SUPERVISOR ("codex" / "kiro" / "antigravity"),
    #: i.e. which project-level MCP config file the Manager registers AgentBridge in. None = the
    #: agent can only be a worker until its registration format is added.
    mcp_client: ClassVar[str | None] = None

    def __init__(self, agent_id: str, config: AgentConfig, bridge_config: BridgeConfig) -> None:
        self.agent_id = agent_id
        self.config = config
        self.bridge_config = bridge_config

    # ------------------------------------------------------------------ description
    @abstractmethod
    def capabilities(self) -> AgentCapabilities: ...

    def sandbox_info(self) -> dict[str, Any]:
        """OS-level isolation of commands in restricted_exec: available True/False/None (unknown)."""
        return {"available": None, "detail": self.enforcement.get("restricted_exec", {}).get("os") or "unknown"}

    def security_options(self) -> list[SecurityOption]:
        """User-switchable boolean security options (none by default)."""
        return []

    #: official install locations tried when the executable is not configured explicitly and is
    #: not on PATH (an MCP client started before the CLI was installed keeps its old PATH).
    fallback_executables: ClassVar[list[str]] = []
    #: tried BEFORE PATH when the executable is not configured explicitly (e.g. a self-updating
    #: copy that is known to be newer than a package-manager copy on PATH).
    preferred_executables: ClassVar[list[str]] = []

    @property
    def executable_name(self) -> str:
        return self.config.executable or self.default_executable

    def resolve(self) -> ResolvedExecutable | None:
        if self.executable_name != self.default_executable:
            return resolve_executable(self.executable_name)
        for candidate in [*self.preferred_executables, self.executable_name, *self.fallback_executables]:
            found = resolve_executable(candidate)
            if found:
                return found
        return None

    def permission_args(self, profile: str) -> list[str]:
        if profile in self.config.permission_args:
            return list(self.config.permission_args[profile])
        if profile == "custom":
            raise BridgeError(
                "invalid_permission_profile",
                f"agent {self.agent_id!r} has no [agents.{self.agent_id}.permission_args].custom configured",
            )
        if profile not in self.default_permission_args:
            raise BridgeError(
                "capability_not_supported",
                f"adapter {self.adapter_name!r} has no mapping for permission profile {profile!r}",
            )
        return list(self.default_permission_args[profile])

    def describe_enforcement(self, profile: str) -> dict[str, str]:
        base = {
            "prompt": "task rules and allowed_paths are given to the worker as instructions",
            "audit": "AgentBridge diffs the worktree against base_commit and flags files outside allowed_paths",
        }
        base.update(self.enforcement.get(profile, {}))
        if profile in self.config.permission_args:
            base["cli"] = f"user-configured args: {self.config.permission_args[profile]}"
        return base

    # ------------------------------------------------------------------ health
    def version_args(self) -> list[str]:
        return ["--version"]

    async def auth_status(self, exe: ResolvedExecutable, timeout: float) -> tuple[bool | None, str | None]:
        """Return (authenticated, detail). None = cannot tell without spending quota."""
        return None, "no quota-free authentication probe for this CLI"

    async def check_availability(self) -> AgentHealth:
        timeout = self.bridge_config.bridge.health_check_timeout_seconds
        health = AgentHealth(
            agent=self.agent_id,
            adapter=self.adapter_name,
            enabled=self.config.enabled,
            status="ok",
            available=False,
            checked_at=iso(utcnow()),
        )
        if not self.config.enabled:
            health.status = "disabled"
            health.detail = "disabled in configuration"
            return health
        exe = self.resolve()
        if exe is None:
            health.status = "not_installed"
            health.detail = f"executable {self.executable_name!r} not found (set [agents.{self.agent_id}].executable to an absolute path)"
            return health
        health.executable = exe.path
        health.entry_type = exe.entry_type
        try:
            code, out, err = await run_simple(exe, self.version_args(), timeout=timeout)
        except BridgeError as exc:
            health.status = "error"
            health.detail = exc.message
            return health
        if code is None:
            health.status = "error"
            health.detail = f"'--version' did not finish within {timeout:.0f}s"
            return health
        if code != 0:
            health.status = "error"
            health.detail = redact(f"version probe exited {code}: {(err or out)[:300]}")
            return health
        health.version = (out or err).splitlines()[0][:200] if (out or err) else None
        try:
            authed, detail = await self.auth_status(exe, timeout)
        except BridgeError as exc:
            # e.g. config_error: the CLI cannot even load its own configuration.
            health.status = "config_error" if exc.code == "config_error" else "error"
            health.detail = redact(exc.message)
            return health
        health.authenticated = authed
        health.detail = redact(detail) if detail else None
        if authed is False:
            health.status = "auth_required"
            return health
        health.available = True
        try:
            health.quota = await self.quota_status(exe, max(timeout, QUOTA_TIMEOUT))
        except BridgeError as exc:
            health.quota = QuotaInfo(supported=True, note=redact(f"quota query failed: {exc.message}")[:300])
        except Exception as exc:  # noqa: BLE001 - a quota lookup must never break the health check
            log.warning("quota query for %s failed: %s", self.agent_id, exc)
            health.quota = QuotaInfo(supported=True, note=redact(f"quota query failed: {exc}")[:300])
        return health

    async def quota_status(self, exe: ResolvedExecutable, timeout: float) -> QuotaInfo | None:
        """Remaining quota from the CLI itself, without a model call. None = not supported."""
        return None

    # ------------------------------------------------------------------ run
    @abstractmethod
    async def build_command(self, request: RunRequest, exe: ResolvedExecutable) -> CommandSpec: ...

    def new_state(self) -> ParseState:
        return ParseState()

    @abstractmethod
    def parse_stdout_line(self, line: str, state: ParseState) -> list[AgentEvent]: ...

    def parse_stderr_line(self, line: str, state: ParseState) -> list[AgentEvent]:
        if line.strip():
            state.stderr_tail.append(line)
            del state.stderr_tail[:-30]
        return []

    @abstractmethod
    def finalize(self, state: ParseState, exit_code: int | None) -> RunOutcome: ...

    def _base_env(self, request: RunRequest, spec: CommandSpec) -> dict[str, str]:
        env = dict(os.environ)
        env.update(spec.env)
        env.update(request.env)
        return env

    async def run(self, request: RunRequest, sink: EventSink) -> RunOutcome:
        exe = self.resolve()
        if exe is None:
            return RunOutcome(
                agent_status="error",
                failure_kind=FailureKind.CLI_NOT_FOUND,
                error_message=f"executable {self.executable_name!r} not found",
            )
        spec = await self.build_command(request, exe)
        process = await ManagedProcess.start(
            exe,
            spec.args,
            cwd=request.cwd,
            env=self._base_env(request, spec),
            job_name=job_name_for(request.task_id),
            stdin=True,
        )
        state = self.new_state()
        await sink.process_started(process.pid, process.create_time)
        await sink.raw("command", " ".join([exe.path, *spec.args]))

        async def pump(lines, stream: str, parser) -> None:
            async for line in lines:
                await sink.raw(stream, line)
                try:
                    events = parser(line, state)
                except Exception as exc:  # noqa: BLE001 - never let a parser bug kill the run
                    log.exception("adapter %s failed to parse %s line", self.adapter_name, stream)
                    events = [AgentEvent(event_type="agent.warning", payload={"message": f"parse error: {exc}"})]
                for event in events:
                    await sink.emit(event)
                if state.session_id and state.session_id != getattr(sink, "session_id", None):
                    await sink.session(state.session_id)

        stdout_task = asyncio.create_task(pump(process.stdout_lines(), "stdout", self.parse_stdout_line))
        stderr_task = asyncio.create_task(pump(process.stderr_lines(), "stderr", self.parse_stderr_line))
        try:
            await process.write_stdin(spec.stdin)
            exit_code = await process.wait()
            # A grandchild may keep the pipes open after the main process exits.
            _, pending = await asyncio.wait({stdout_task, stderr_task}, timeout=5)
            if pending:
                await process.terminate_tree()
                _, pending = await asyncio.wait(pending, timeout=5)
                for task in pending:
                    task.cancel()
            for task in (stdout_task, stderr_task):
                if task.done() and not task.cancelled() and task.exception():
                    log.warning("output pump failed: %s", task.exception())
            outcome = self.finalize(state, exit_code)
            outcome.exit_code = exit_code
            if state.unknown_types:
                outcome.warnings.append(
                    f"unrecognized {self.adapter_name} event types: {sorted(state.unknown_types)[:20]}"
                )
            return outcome
        finally:
            await process.terminate_tree()
            for task in (stdout_task, stderr_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            process.close()

    # ------------------------------------------------------------------ helpers
    def outcome_from_state(self, state: ParseState, exit_code: int | None) -> RunOutcome:
        """Generic conclusion used by adapters after their specific checks."""
        summary = state.final_text or (state.messages[-1] if state.messages else None)
        error_text = "; ".join(state.errors) if state.errors else None
        if exit_code == 0 and not state.errors and state.agent_status in (None, "success"):
            return RunOutcome(
                agent_status="success", session_id=state.session_id, summary=summary,
                usage=state.usage, warnings=list(state.warnings),
            )
        if not error_text:
            tail = "\n".join(state.stderr_tail[-10:])
            error_text = redact(tail) or f"process exited with code {exit_code}"
        kind = classify_error_text(error_text)
        if exit_code not in (0, None) and kind == FailureKind.AGENT_ERROR and not state.errors:
            kind = FailureKind.PROCESS_ERROR
        return RunOutcome(
            agent_status="error", session_id=state.session_id, summary=summary,
            error_message=clip(error_text, 4000), failure_kind=kind, usage=state.usage,
            warnings=list(state.warnings),
        )
