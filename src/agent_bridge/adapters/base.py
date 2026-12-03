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
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol

from pydantic import BaseModel, Field

from ..config import MODEL_NAME_RE, AgentConfig, BridgeConfig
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
class RunProgress:
    """Mutable snapshot of a run, filled in by the adapter while it parses output.

    The scheduler keeps this object outside ``adapter.run()`` so that a run cut short — timeout,
    cancellation — can still report what the worker had already produced. Without it a timeout
    discards the model's whole answer even when the CLI had streamed most of it."""

    summary: str | None = None
    session_id: str | None = None


@dataclass
class RunRequest:
    task_id: str
    agent_id: str
    prompt: str
    cwd: Path
    permission_profile: str
    model: str | None = None
    reasoning_effort: str | None = None
    context_window: int | None = None
    resume_session_id: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    progress: RunProgress = field(default_factory=RunProgress)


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


class KnobSupport(BaseModel):
    """Whether one run-time model knob can be passed to this CLI, and within which values.

    ``supported = False`` means AgentBridge refuses a value instead of silently ignoring it:
    the whole point of these knobs is that the supervisor can see what the worker will run with.
    """

    supported: bool
    #: closed set of accepted labels (reasoning effort)
    allowed: list[str] = Field(default_factory=list)
    #: inclusive token range (context window)
    minimum: int | None = None
    maximum: int | None = None
    #: what the knob actually does in this CLI, and why it is unavailable when supported is False
    note: str | None = None
    #: CLI switch the value ends up in, e.g. "-c model_reasoning_effort=high" or "--effort high"
    switch: str | None = None


class TuningSupport(BaseModel):
    """The three knobs a supervisor needs in order to know how a worker will run."""

    model: KnobSupport
    reasoning_effort: KnobSupport
    context_window: KnobSupport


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
    #: reasoning-effort labels this CLI accepts (empty = it has no such switch)
    effort_values: ClassVar[tuple[str, ...]] = ()
    #: inclusive token range for an explicit context window (None = the CLI has no such switch)
    context_window_range: ClassVar[tuple[int, int] | None] = None
    #: what ``context_window`` maps to in this CLI (shown in Manager and list_agents)
    context_window_note: ClassVar[str] = ""
    #: argv prefix for the model name
    model_switch: ClassVar[tuple[str, ...]] = ("--model",)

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

    # ------------------------------------------------------------------ model tuning
    def tuning_support(self) -> TuningSupport:
        """Which of model / reasoning effort / context window this CLI can be told to use."""
        efforts = list(self.effort_values)
        window = self.context_window_range
        return TuningSupport(
            model=KnobSupport(supported=True, note="每次任务都可用 dispatch_task 的 model 覆盖", switch=" ".join(self.model_switch)),
            reasoning_effort=KnobSupport(
                supported=bool(efforts), allowed=efforts,
                note=None if efforts else f"{self.adapter_name} CLI 没有设置思考强度的参数；AgentBridge 不会假装设置成功",
                switch=" ".join(self._effort_args_template()) if efforts else None,
            ),
            context_window=KnobSupport(
                supported=window is not None,
                minimum=window[0] if window else None,
                maximum=window[1] if window else None,
                note=self.context_window_note or (None if window else f"{self.adapter_name} CLI 没有设置上下文窗口的参数"),
                switch=" ".join(self._context_window_args_template()) if window else None,
            ),
        )

    def _effort_args_template(self) -> list[str]:
        """Example argv for the reasoning-effort knob (only used for display)."""
        return ["--effort", "<level>"]

    def _context_window_args_template(self) -> list[str]:
        """Example argv for the context-window knob (only used for display)."""
        return ["<tokens>"]

    def check_tuning(self, model: str | None = None, reasoning_effort: str | None = None,
                     context_window: int | None = None) -> None:
        """Reject knobs this CLI cannot honour instead of silently dropping them."""
        support = self.tuning_support()
        if model and not MODEL_NAME_RE.match(model):
            raise BridgeError("invalid_model", f"model name has unexpected characters: {model!r}")
        if reasoning_effort:
            knob = support.reasoning_effort
            if not knob.supported:
                raise BridgeError("capability_not_supported", f"agent {self.agent_id!r} ({self.adapter_name}) 无法设置思考强度：{knob.note}")
            if reasoning_effort not in knob.allowed:
                raise BridgeError(
                    "invalid_argument",
                    f"reasoning_effort {reasoning_effort!r} 不受 {self.adapter_name} 支持；可选：{', '.join(knob.allowed)}"
                    "（其他取值可通过 [agents.<id>.extra_args] 自行传入）",
                )
        if context_window is not None:
            knob = support.context_window
            if not knob.supported:
                raise BridgeError("capability_not_supported", f"agent {self.agent_id!r} ({self.adapter_name}) 无法设置上下文窗口：{knob.note}")
            if knob.minimum is not None and not knob.minimum <= context_window <= (knob.maximum or context_window):
                raise BridgeError(
                    "invalid_argument",
                    f"context_window={context_window} 超出 {self.adapter_name} 实际可生效的范围 "
                    f"{knob.minimum}–{knob.maximum}：超过模型上限的部分会被静默钳制，填了也不会生效。"
                    "确需尝试更大值请用 [agents.<id>.extra_args] 直接传 CLI 参数",
                )

    def effort_args(self, effort: str) -> list[str]:
        """argv for one reasoning-effort label (validated by check_tuning first)."""
        return ["--effort", effort]

    def context_window_args(self, tokens: int) -> list[str]:
        """argv for an explicit context window; adapters without the switch never get here."""
        raise BridgeError("capability_not_supported", f"adapter {self.adapter_name!r} cannot set a context window")

    def tuning_args(self, model: str | None, reasoning_effort: str | None, context_window: int | None) -> list[str]:
        """All model-tuning argv for one run, in a stable order: model, effort, context window."""
        self.check_tuning(model, reasoning_effort, context_window)
        args: list[str] = []
        if model:
            args += [*self.model_switch, model]
        if reasoning_effort:
            args += self.effort_args(reasoning_effort)
        if context_window is not None:
            args += self.context_window_args(context_window)
        return args

    def resolved_tuning(self, request: RunRequest) -> tuple[str | None, str | None, int | None]:
        """Per-task value if the task set one, else the agent's configured default."""
        return (
            request.model or self.config.model,
            request.reasoning_effort or self.config.reasoning_effort,
            request.context_window if request.context_window is not None else self.config.context_window,
        )

    def tuning_args_for(self, request: RunRequest) -> list[str]:
        return self.tuning_args(*self.resolved_tuning(request))

    def cli_defaults(self) -> dict[str, Any]:
        """What the CLI itself would use when AgentBridge sets nothing (empty = cannot tell)."""
        return {}

    async def available_models(self, timeout: float = 40.0) -> list[dict[str, Any]]:
        """Model choices the CLI itself reports, for the Manager's model picker.

        Each item: ``{"id", "label", "context_window", "max_context_window", "note"}``; missing
        keys are None. Empty list = this CLI has no way to list models (the Manager then keeps a
        free-text field). Never raises for a merely missing/unparsable list: the caller decides.
        """
        return []

    def effective_tuning(self) -> dict[str, Any]:
        """Configured values plus what will actually be used — the answer to "what is unknown".

        ``configured`` comes from ``[agents.<id>]``; ``effective`` falls back to what the CLI's
        own configuration says when the adapter can read it. ``None`` with a note means "the CLI
        decides and AgentBridge cannot see it", which is reported honestly rather than guessed.
        """
        support = self.tuning_support().model_dump()
        defaults = self.cli_defaults()
        out: dict[str, Any] = {}
        for key, configured in (("model", self.config.model),
                                ("reasoning_effort", self.config.reasoning_effort),
                                ("context_window", self.config.context_window)):
            knob = support[key]
            entry: dict[str, Any] = {"configured": configured, "supported": knob["supported"],
                                     "task_override": knob["supported"]}
            if knob["allowed"]:
                entry["allowed"] = knob["allowed"]
            if knob["minimum"] is not None:
                entry["range"] = [knob["minimum"], knob["maximum"]]
            if knob["switch"]:
                entry["switch"] = knob["switch"]
            if not knob["supported"]:
                entry["note"] = knob["note"]
            elif configured is not None:
                entry["effective"] = configured
                entry["source"] = "agents.toml"
            elif defaults.get(key) is not None:
                entry["effective"] = defaults[key]
                entry["source"] = defaults.get("source") or "CLI 自身配置"
                # the CLI may clamp or reinterpret its own value (e.g. codex caps the window)
                if defaults.get(f"{key}_note"):
                    entry["note"] = defaults[f"{key}_note"]
            else:
                entry["effective"] = None
                entry["source"] = "CLI 默认（AgentBridge 无法读取）"
                if defaults.get("note"):
                    entry["note"] = defaults["note"]
            out[key] = entry
        return out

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
        last_sync = 0.0

        async def pump(lines, stream: str, parser) -> None:
            nonlocal last_sync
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
                # Throttled: adapters may re-join the whole answer, so keep it off the hot path.
                now = time.monotonic()
                if now - last_sync >= 2.0:
                    last_sync = now
                    self.sync_progress(request, state)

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
            # First, before any await: a cancellation may abort the cleanup below, and the
            # scheduler needs this snapshot to report partial work instead of losing it.
            self.sync_progress(request, state)
            await process.terminate_tree()
            for task in (stdout_task, stderr_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            process.close()

    # ------------------------------------------------------------------ helpers
    def partial_text(self, state: ParseState) -> str | None:
        """Best text produced so far, used when the run is cut short (timeout / cancellation).

        Adapters that stream into their own buffer (``state.extra["chunks"]``) override this."""
        return state.final_text or (state.messages[-1] if state.messages else None)

    def sync_progress(self, request: RunRequest, state: ParseState) -> None:
        """Publish the current snapshot so the scheduler can keep it if this run is killed."""
        text = self.partial_text(state)
        if text:
            request.progress.summary = text
        if state.session_id:
            request.progress.session_id = state.session_id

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
