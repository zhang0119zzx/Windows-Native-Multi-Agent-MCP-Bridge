"""Google Antigravity CLI adapter (``agy`` headless, stream-json in and out).

Verified with agy 1.5.22 on Windows 10 21H2 (see docs/agent-compatibility.md).
``--input-format stream-json --output-format stream-json`` reads one JSON user message per line
from stdin; closing stdin ends the session after the current turn. Output events are ``init`` /
``step_update`` / ``result`` (with ``denied_actions`` when headless mode refused something).

Permissions: headless mode cannot answer approval prompts, so anything that would ask is
refused, and agy 1.5.22 then ends the turn, often without any output. restricted_exec passes a
per-session ``--settings`` allow-list of build/test command lines (never saved to settings.json).
On Windows 10 the agy terminal sandbox is unavailable (it needs Windows 11 24H2), so those
allowed commands run without OS isolation; ``--sandbox`` is still passed so newer systems use it.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from ..errors import BridgeError
from ..models import AgentCapabilities, AgentEvent, FailureKind, QuotaInfo, QuotaWindow, RunOutcome
from .base import (
    BaseAgentAdapter,
    CommandSpec,
    ParseState,
    RunRequest,
    SecurityOption,
    classify_error_text,
    clip,
    parse_json_line,
    validate_session_id,
)
from ..processes.windows import ResolvedExecutable, run_simple

_PERMISSION_NOTICE = re.compile(r"permission|approval|not allowed|denied|soft-den", re.IGNORECASE)

#: Shown by AgentBridge Manager before allow_unsandboxed_exec can be switched on.
UNSANDBOXED_RISK = (
    "当前 Windows 环境不支持 Antigravity 原生命令沙箱。启用此选项后，Antigravity 将能够在没有操作系统沙箱保护的情况下"
    "执行已授权命令。命令白名单、Git Worktree 和 Windows Job Objects 不构成完整安全隔离。请仅在可信项目中使用。"
    "\n补充：白名单包含 python、node 等解释器，它们可以执行任意代码（例如 python -c \"...\"），"
    "因此开启后 Worker 实际上可以以你的 Windows 账户运行任意程序。"
)

# Arguments may not contain shell chaining/redirection characters, so an allowed prefix cannot
# smuggle a second command ("python x; whoami"). agy matches regex rules against the whole line
# for Windows shells.
_ARGS = r"( [^;&|<>`$\r\n]*)?"
#: Full-command-line regexes allowed in restricted_exec. Override with options.exec_allow.
DEFAULT_EXEC_ALLOW = [
    "python" + _ARGS, "python3" + _ARGS, "py" + _ARGS, "pytest" + _ARGS, "uv run" + _ARGS,
    "node" + _ARGS, "npm (test|run (test|build))" + _ARGS, "npx (vitest|jest)" + _ARGS,
    "dotnet (build|test)" + _ARGS, "cargo (build|test)" + _ARGS, "go (build|test)" + _ARGS,
    "mvn (test|package)" + _ARGS, "gradle (test|build)" + _ARGS,
    "git (status|diff|log|show)" + _ARGS,
]

_NO_SHELL_NOTE = {
    "read_only": (
        "Environment note: shell/terminal commands are NOT available in this run (headless mode denies them "
        "and the run stops). Use file tools only: list_dir, find_by_name, grep_search, view_file."
    ),
    "workspace_write": (
        "Environment note: shell/terminal commands are NOT available in this run (headless mode denies them "
        "and the run stops). Use file tools instead: list_dir, find_by_name, grep_search, view_file to read; "
        "write_to_file, replace_file_content to edit. Do not try to run tests; the supervisor runs them."
    ),
    "restricted_exec": (
        "Environment note: only build/test commands are allowed in this run, for example "
        "`python -m unittest ...`, `python -m pytest ...`, `npm test`, `dotnet test`, `cargo test`, `go test ./...`, "
        "and `git status` / `git diff` / `git log`. Run one command per tool call and do not chain commands with "
        "; & | or use redirection. Any other command is denied and ends the run. Use file tools to list, read and edit files."
    ),
}


_COMMAND_GRANTS = ("command(", "unsandboxed(", "always-proceed")
#: agy's own settings files that may hold permission rules (user level, and inside the worktree).
USER_SETTINGS_FILES = (r"~\.gemini\antigravity-cli\settings.json", r"~\.gemini\settings.json")
WORKSPACE_SETTINGS_FILES = (r".agents\settings.json", r".gemini\settings.json")


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def settings_text_grants(text: str) -> bool:
    """Decode the JSON (so escapes such as \\u0063ommand are seen as agy sees them) and look for command
    grants in every string. Anything that is not valid JSON counts as granting (fail closed)."""
    try:
        decoded = _strings(json.loads(text)) if text.strip() else []
    except ValueError:
        return True
    blob = "\n".join(decoded).lower()
    return any(marker in blob for marker in _COMMAND_GRANTS)


def grants_commands(args: list[str]) -> bool:
    """True if agy CLI args would allow running commands: always-proceed, or --settings (inline JSON or
    a file) containing command(...) / unsandboxed(...) rules. Unparsable values, unreadable files and
    relative settings paths (agy would resolve them in the worktree) count as granting: fail closed."""
    if any(marker in arg.lower() for arg in args for marker in _COMMAND_GRANTS):
        return True
    for i, arg in enumerate(args):
        value = None
        if arg == "--settings" and i + 1 < len(args):
            value = args[i + 1]
        elif arg.startswith("--settings="):
            value = arg.split("=", 1)[1]
        if value is None:
            continue
        if value.lstrip().startswith("{"):
            if settings_text_grants(value):
                return True
            continue
        path = Path(os.path.expandvars(value)).expanduser()
        if not path.is_absolute():
            return True
        try:
            if settings_text_grants(path.read_text(encoding="utf-8")):
                return True
        except (OSError, UnicodeDecodeError):
            return True
    return False


def usage_summary(data: dict[str, Any]) -> str:
    """One line from ``agy usage --json``: remaining fraction per model group and window."""
    groups = ((data.get("command") or {}).get("data") or {}).get("groups") or []
    parts = []
    exhausted = False
    for group in groups if isinstance(groups, list) else []:
        buckets = []
        for bucket in group.get("buckets") or []:
            fraction = bucket.get("remaining_fraction")
            if isinstance(fraction, (int, float)):
                exhausted = exhausted or fraction <= 0
                label = {"weekly": "week", "5h": "5h"}.get(str(bucket.get("window")), str(bucket.get("window")))
                buckets.append(f"{label} {round(fraction * 100)}%")
        if buckets:
            parts.append(f"{group.get('name')}: " + ", ".join(buckets))
    if not parts:
        return "quota remaining: unknown"
    prefix = "QUOTA EXHAUSTED for a model group; " if exhausted else ""
    return prefix + "quota remaining: " + "; ".join(parts)


def antigravity_quota(data: dict[str, Any]) -> QuotaInfo:
    """Each model group has a weekly and a 5-hour bucket; a task fails when either is empty."""
    groups = ((data.get("command") or {}).get("data") or {}).get("groups") or []
    windows = []
    for group in groups if isinstance(groups, list) else []:
        for bucket in group.get("buckets") or []:
            fraction = bucket.get("remaining_fraction")
            if not isinstance(fraction, (int, float)):
                continue
            window = {"weekly": "每周", "5h": "5 小时"}.get(str(bucket.get("window")), str(bucket.get("window")))
            reset = bucket.get("reset_time")
            windows.append(QuotaWindow(
                label=f"{group.get('name')} · {window}", remaining_percent=round(fraction * 100, 1),
                resets_at=None if not reset or str(reset).startswith("1970") else str(reset),
            ))
    exhausted = None
    if windows:
        # exhausted only if every model group has an empty bucket (another group may still work)
        by_group: dict[str, bool] = {}
        for w in windows:
            name = w.label.split(" · ")[0]
            by_group[name] = by_group.get(name, False) or (w.remaining_percent or 0) <= 0
        exhausted = all(by_group.values())
    return QuotaInfo(supported=True, source="agy usage", windows=windows, exhausted=exhausted,
                     note="同组模型共享额度；任一窗口用完，该组模型就不可用" if windows else "agy usage returned no quota groups")


def settings_files_grant(paths: list[Path]) -> list[str]:
    """Existing agy settings files among ``paths`` that grant commands (or cannot be read/parsed)."""
    found = []
    for path in paths:
        try:
            if path.is_file() and settings_text_grants(path.read_text(encoding="utf-8")):
                found.append(str(path))
        except (OSError, UnicodeDecodeError):
            found.append(str(path))
    return found


class AntigravityAdapter(BaseAgentAdapter):
    adapter_name = "antigravity"
    default_executable = "agy"
    fallback_executables = [r"%LOCALAPPDATA%\agy\bin\agy.exe"]
    default_permission_args = {
        "read_only": ["--mode", "plan"],
        "workspace_write": ["--mode", "accept-edits"],
        # restricted_exec is generated in permission_args() (needs the command allow-list)
    }
    enforcement = {
        "read_only": {
            "cli": "--mode plan; commands and anything needing approval are refused in headless mode",
            "os": "none",
        },
        "workspace_write": {
            "cli": "--mode accept-edits: workspace file edits auto-approved; commands and outside-workspace writes refused",
            "os": "none",
        },
        "restricted_exec": {
            "cli": "--mode accept-edits plus a per-session allow-list of build/test command lines (--settings); other commands refused",
            "os": "--sandbox requested; agy's terminal sandbox needs Windows 11 24H2, so on Windows 10 allowed commands run WITHOUT OS isolation",
        },
    }
    mcp_client = "antigravity"
    #: agy --effort (verified with 1.5.22: "Reasoning effort for the current CLI session
    #: (low|medium|high|xhigh|max)"). agy has no context-window switch.
    effort_values = ("low", "medium", "high", "xhigh", "max")
    context_window_note = "agy 没有设置上下文窗口的参数；窗口由所选模型与 Antigravity 自身配置决定"

    # ------------------------------------------------------------------ command-execution gate
    def _unsandboxed_allowed(self) -> bool:
        return bool(self.config.options.get("allow_unsandboxed_exec", False))

    def _exec_permitted(self) -> bool:
        return self.os_sandbox_supported() or self._unsandboxed_allowed()

    def _raw_args(self, profile: str) -> list[str]:
        """CLI args of a profile WITHOUT the gate (for descriptions); [] if the profile has no mapping."""
        if profile in self.config.permission_args:
            return list(self.config.permission_args[profile])
        return list(self.default_permission_args.get(profile, []))

    def _runs_commands(self, profile: str, args: list[str]) -> bool:
        return profile == "restricted_exec" or grants_commands(args + list(self.config.extra_args))

    def _check_settings_files(self, workspace: Path | None) -> None:
        """agy also reads its own settings files; command allow rules there would let any profile run
        commands without a sandbox. Refuse while the gate is closed (fail closed on unreadable files)."""
        if self._exec_permitted():
            return
        paths = [Path(os.path.expanduser(p)) for p in USER_SETTINGS_FILES]
        if workspace is not None:
            paths += [workspace / p for p in WORKSPACE_SETTINGS_FILES]
        found = settings_files_grant(paths)
        if found:
            raise BridgeError(
                "capability_not_supported",
                f"agy settings file(s) {', '.join(found)} contain command allow rules (or cannot be parsed). This system has no "
                "agy terminal sandbox and allow_unsandboxed_exec = false, so AgentBridge refuses Antigravity tasks "
                "until those rules are removed (or no-sandbox execution is enabled in AgentBridge Manager).",
            )

    def _check_exec_gate(self, profile: str, args: list[str]) -> None:
        """No OS sandbox + allow_unsandboxed_exec = false => refuse restricted_exec and ANY other profile
        whose (user-configured) args or extra_args would let agy run commands. Hand-written
        permission_args / extra_args only take effect after this gate."""
        if self._exec_permitted():
            return
        self._check_settings_files(None)
        if not self._runs_commands(profile, args):
            return
        if profile == "restricted_exec":
            raise BridgeError(
                "capability_not_supported",
                "restricted_exec for Antigravity needs agy's terminal sandbox, which requires Windows 11 24H2+. "
                "On this system allowed commands (python, node, ...) would run without OS isolation, and they can "
                "execute arbitrary code. Use another worker for build/test tasks, or opt in explicitly with "
                "[agents.<id>.options] allow_unsandboxed_exec = true (AgentBridge Manager: Security page). "
                "Hand-written permission_args do not bypass this check.",
            )
        raise BridgeError(
            "capability_not_supported",
            f"the configured CLI arguments of agent {self.agent_id!r} for profile {profile!r} (permission_args / extra_args) "
            "would let agy run commands (command(...) / unsandboxed(...) allow rules or always-proceed), but this system "
            "has no agy terminal sandbox and allow_unsandboxed_exec = false",
        )

    def describe_enforcement(self, profile: str) -> dict[str, str]:
        base = super().describe_enforcement(profile)
        args = self._raw_args(profile) if profile != "restricted_exec" or profile in self.config.permission_args else ["--sandbox"]
        if not self._runs_commands(profile, args):
            return base
        if self.os_sandbox_supported():
            base["os"] = ("agy terminal sandbox (--sandbox)" if "--sandbox" in args else
                          "agy terminal sandbox is available, but the configured args do not pass --sandbox: commands run WITHOUT OS isolation")
        elif self._unsandboxed_allowed():
            base["os"] = ("NONE: this Windows build has no agy terminal sandbox (needs Windows 11 24H2); commands allowed by the "
                          "CLI rules run WITHOUT OS isolation because allow_unsandboxed_exec = true")
        else:
            base["os"] = ("refused: this Windows build has no agy terminal sandbox and allow_unsandboxed_exec = false, "
                          "so tasks with this profile are not dispatched")
        return base

    def sandbox_info(self) -> dict[str, Any]:
        if self.os_sandbox_supported():
            return {"available": True, "detail": "agy terminal sandbox (--sandbox) is supported on this Windows build"}
        return {"available": False, "detail": "agy terminal sandbox requires Windows 11 24H2 (build 26100) or later"}

    def security_options(self) -> list[SecurityOption]:
        return [SecurityOption(
            key="allow_unsandboxed_exec",
            label="允许无沙箱执行 restricted_exec",
            value=bool(self.config.options.get("allow_unsandboxed_exec", False)),
            default=False,
            relevant=not self.os_sandbox_supported(),
            requires_confirmation=True,
            description=(
                "关闭（默认）：本机没有 agy 终端沙箱时，派发 restricted_exec 返回 capability_not_supported。"
                "开启：restricted_exec 使用 --mode accept-edits 与每次运行的命令白名单（--settings），"
                "白名单以外的命令被 agy 拒绝；没有操作系统隔离。"
                "手动配置的 permission_args / extra_args 不能绕过此开关：关闭时，任何会让 agy 执行命令的参数都会被拒绝。"
            ),
            risk=UNSANDBOXED_RISK,
        )]

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            non_interactive=True,
            structured_output=True,
            session_resume=True,
            cancel=True,
            send_message=False,
            verified_on_this_machine=True,
            notes=[
                "headless via `agy --input-format stream-json --output-format stream-json`",
                "resume via `--conversation <conversation_id>`",
                "commands are refused in read_only/workspace_write; restricted_exec allows build/test command lines only",
                "multi-turn stdin streaming could support send_message; planned for Phase 2",
            ],
        )

    def _exec_allow(self) -> list[str]:
        patterns = self.config.options.get("exec_allow", DEFAULT_EXEC_ALLOW)
        if not isinstance(patterns, list) or not patterns:
            raise BridgeError("config_error", "options.exec_allow must be a non-empty list of command-line regexes")
        for pattern in patterns:
            if not isinstance(pattern, str) or pattern.strip() in ("", "*", ".*", ".+"):
                raise BridgeError("config_error", f"options.exec_allow entry {pattern!r} would allow every command")
            try:
                re.compile(pattern)
            except re.error as exc:
                raise BridgeError("config_error", f"invalid regex in options.exec_allow: {pattern!r}: {exc}") from exc
        return patterns

    async def auth_status(self, exe: ResolvedExecutable, timeout: float) -> tuple[bool | None, str | None]:
        """``agy usage --json`` reads the account quota: no model call (all token counts 0, verified
        with agy 1.5.22) and it only works when logged in. The remaining quota goes into the detail."""
        code, out, err = await run_simple(exe, ["usage", "--json"], timeout=timeout)
        if code is None:
            return None, "`agy usage` timed out"
        data = parse_json_line(out.splitlines()[-1] if out else "") or {}
        self._usage = None
        if code == 0 and data.get("status") == "SUCCESS":
            self._usage = data
            return True, "logged in (agy usage); " + usage_summary(data)
        text = f"{data.get('error') or data.get('response') or ''} {err} {out}".strip()
        if classify_error_text(text) == FailureKind.AUTH_REQUIRED:
            return False, clip(text, 300) or "not logged in (run `agy` once to log in)"
        return None, f"`agy usage` failed (exit {code}): {clip(text, 300)}"

    _usage: dict[str, Any] | None = None

    async def quota_status(self, exe: ResolvedExecutable, timeout: float) -> QuotaInfo | None:
        """From the ``agy usage --json`` call made by auth_status in the same health check."""
        if not self._usage:
            return QuotaInfo(supported=True, source="agy usage", note="agy usage returned no data")
        return antigravity_quota(self._usage)

    async def available_models(self, timeout: float = 40.0) -> list[dict[str, Any]]:
        """``agy models``: tab-separated ``id<TAB>label`` after a "Fetching available models..." line."""
        exe = self.resolve()
        if exe is None:
            raise BridgeError("cli_not_found", f"executable {self.executable_name!r} not found")
        code, out, err = await run_simple(exe, ["models"], timeout=timeout)
        if code != 0:
            raise BridgeError("agent_error", f"agy models failed (exit {code}): {clip(err or out, 300)}")
        models = []
        for line in (out or "").splitlines():
            parts = line.split("\t")
            if len(parts) < 2 or not parts[0].strip() or " " in parts[0].strip():
                continue
            models.append({"id": parts[0].strip(), "label": parts[1].strip() or parts[0].strip(),
                           "context_window": None, "max_context_window": None, "note": None})
        if not models:
            raise BridgeError("agent_error", f"agy models returned no model list: {clip(out, 300)}")
        return models

    @staticmethod
    def os_sandbox_supported() -> bool:
        """agy 1.5.22: "sandboxing on Windows requires Windows 11 24H2 or later" (build 26100)."""
        import sys

        if sys.platform != "win32":
            return True
        return sys.getwindowsversion().build >= 26100

    def permission_args(self, profile: str) -> list[str]:
        if profile == "restricted_exec" and profile not in self.config.permission_args:
            self._check_exec_gate(profile, [])
            allow = []
            for pattern in self._exec_allow():
                allow += [f"command(regex:{pattern})", f"unsandboxed(regex:{pattern})"]
            settings = {"permissions": {"allow": allow}}
            return ["--mode", "accept-edits", "--sandbox", "--settings", json.dumps(settings, separators=(",", ":"))]
        args = super().permission_args(profile)
        self._check_exec_gate(profile, args)
        return args

    async def build_command(self, request: RunRequest, exe: ResolvedExecutable) -> CommandSpec:
        # No --disable-slash-commands: agy 1.5.22 warns that it makes --mode ineffective. Prompts
        # composed by AgentBridge always start with "#", and slash commands in stream-json input
        # end the session with an ERROR result instead of running.
        args = ["--input-format", "stream-json", "--output-format", "stream-json"]
        args += self.permission_args(request.permission_profile)
        self._check_settings_files(request.cwd)  # settings files inside the worktree
        args += self.tuning_args_for(request)
        if request.resume_session_id:
            args += ["--conversation", validate_session_id(request.resume_session_id)]
        args += list(self.config.extra_args)
        content = request.prompt
        # agy 1.5.22 ends the turn silently after a refused command, so tell the worker up front what it
        # may run (skipped when the user maps the profile to custom args or disables the note).
        note = _NO_SHELL_NOTE.get(request.permission_profile)
        if note and request.permission_profile not in self.config.permission_args and self.config.options.get("shell_note", True):
            content = f"{content}\n\n{note}"
        message = {"event": "user", "message": {"content": content}}
        stdin = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        return CommandSpec(args=args, stdin=stdin)

    def new_state(self) -> ParseState:
        state = ParseState()
        state.extra.update(buffers={}, tools_seen=set())
        return state

    def parse_stdout_line(self, line: str, state: ParseState) -> list[AgentEvent]:
        obj = parse_json_line(line)
        if obj is None:
            return []
        event = obj.get("event")
        if event == "init":
            init = obj.get("init") or {}
            state.session_id = obj.get("conversation_id") or init.get("conversation_id") or state.session_id
            mode = init.get("permission_mode")
            state.extra["permission_mode"] = mode
            if mode == "always-proceed":
                state.warnings.append("antigravity reported permission_mode=always-proceed")
            return []
        if event == "step_update":
            return self._step(obj.get("step_update") or {}, state)
        if event == "result":
            result = obj.get("result") or {}
            state.session_id = result.get("conversation_id") or state.session_id
            state.extra["result_status"] = result.get("status")
            state.final_text = result.get("response") or state.final_text
            state.usage = result.get("usage")
            state.completed = True
            events = [AgentEvent(event_type="agent.usage", payload={"usage": state.usage})] if state.usage else []
            # Observed with agy 1.5.22: actions headless mode could not approve are listed here.
            denied = [d for d in (result.get("denied_actions") or []) if isinstance(d, dict)]
            state.extra["denied_actions"] = denied
            for action in denied:
                events.append(AgentEvent(event_type="agent.permission_required", payload={
                    "action": action.get("action"), "tool": action.get("display_name"), "outcome": "auto-denied (headless)",
                }))
            if result.get("error"):
                state.errors.append(str(result["error"]))
                events.append(AgentEvent(event_type="agent.error", payload={"message": str(result["error"])}))
            return events
        state.unknown_types.add(str(event))
        return []

    def _step(self, step: dict[str, Any], state: ParseState) -> list[AgentEvent]:
        state.session_id = step.get("conversation_id") or state.session_id
        stype = step.get("step_type")
        done = step.get("state") in ("DONE", "ERROR")  # a denied tool call ends in state ERROR
        index = step.get("step_index")
        if stype == "agent_response":
            buffers: dict[Any, str] = state.extra["buffers"]
            buffers[index] = buffers.get(index, "") + (step.get("text_delta") or "")
            if done:
                text = buffers.pop(index, "")
                if text.strip():
                    state.messages.append(text)
                    return [AgentEvent(event_type="agent.message", payload={"text": text})]
            return []
        if stype == "tool":
            info = step.get("tool_info") or {}
            name = step.get("tool_name") or info.get("name")
            events: list[AgentEvent] = []
            if index not in state.extra["tools_seen"]:
                state.extra["tools_seen"].add(index)
                events.append(AgentEvent(event_type="agent.tool_call", payload={"tool": name, "parameters": clip(json.dumps(info.get("parameters"), ensure_ascii=False), 1000)}))
            if done:
                error = info.get("error")
                events.append(AgentEvent(event_type="agent.tool_result", payload={"tool": name, "output": clip(info.get("output"), 2000), "error": error}))
                if error and _PERMISSION_NOTICE.search(json.dumps(error)):
                    events.append(AgentEvent(event_type="agent.permission_required", payload={"tool": name, "detail": error}))
            return events
        if step.get("subagent_info"):
            return [AgentEvent(event_type="agent.tool_call", payload={"tool": "subagent", "detail": clip(json.dumps(step["subagent_info"], ensure_ascii=False), 1000)})] if done else []
        if stype in ("user_input", "checkpoint", "error_message", None):
            # error_message steps carry no text; the error arrives in the result event / stderr.
            return []
        state.unknown_types.add(f"step:{stype}")
        return []

    def parse_stderr_line(self, line: str, state: ParseState) -> list[AgentEvent]:
        super().parse_stderr_line(line, state)
        if line.startswith("AGY_ERROR:"):
            # Observed with agy 1.5.22: AGY_ERROR: {"short_error":..., "status":"RESOURCE_EXHAUSTED", "error_code":429, ...}
            detail = parse_json_line(line[len("AGY_ERROR:"):]) or {}
            state.extra["agy_error"] = f"{detail.get('status', '')} {detail.get('error_code', '')} {detail.get('short_error', '')}".strip()
            return [AgentEvent(event_type="agent.error", payload={"message": clip(state.extra["agy_error"], 500)})]
        if _PERMISSION_NOTICE.search(line):
            return [AgentEvent(event_type="agent.permission_required", payload={"detail": clip(line, 500)})]
        return []

    def finalize(self, state: ParseState, exit_code: int | None) -> RunOutcome:
        outcome = self._conclude(state, exit_code)
        status = state.extra.get("result_status")
        outcome.agent_reported = f"result:{status}" if status else None
        return outcome

    def _conclude(self, state: ParseState, exit_code: int | None) -> RunOutcome:
        status = state.extra.get("result_status")
        if status == "CANCELED":
            return RunOutcome(agent_status="cancelled", session_id=state.session_id, summary=state.final_text,
                              failure_kind=FailureKind.CANCELLED, error_message="antigravity reported CANCELED")
        if status == "INTERRUPTED":
            return RunOutcome(agent_status="interrupted", session_id=state.session_id, summary=state.final_text,
                              failure_kind=FailureKind.INTERRUPTED, error_message="antigravity reported INTERRUPTED")
        if status == "WAITING":
            return RunOutcome(agent_status="error", session_id=state.session_id, summary=state.final_text,
                              failure_kind=FailureKind.PERMISSION_DENIED,
                              error_message="antigravity stopped while waiting for input or approval (headless mode cannot approve)")
        denied = state.extra.get("denied_actions") or []
        if denied:
            names = sorted({str(d.get("display_name") or d.get("action")) for d in denied})
            if status == "SUCCESS" and not (state.final_text or "").strip() and not state.messages:
                return RunOutcome(
                    agent_status="error", session_id=state.session_id, usage=state.usage,
                    failure_kind=FailureKind.PERMISSION_DENIED,
                    error_message=(
                        f"antigravity stopped without output after headless mode auto-denied: {names}. "
                        "Use a permission profile that allows it, or add an allow rule via "
                        "[agents.<id>.permission_args] (agy --settings)."
                    ),
                )
            state.warnings.append(f"headless mode auto-denied these actions: {names}")
        if status not in (None, "SUCCESS") and not state.errors:
            state.errors.append(f"antigravity result status {status}")
        if status is None and exit_code == 0 and not state.errors:
            state.errors.append("agy exited without a result event")
        outcome = self.outcome_from_state(state, exit_code)
        if outcome.agent_status == "error" and outcome.failure_kind in (FailureKind.PROCESS_ERROR, FailureKind.AGENT_ERROR):
            outcome.failure_kind = classify_error_text(f"{outcome.error_message} {state.extra.get('agy_error', '')}")
        return outcome
