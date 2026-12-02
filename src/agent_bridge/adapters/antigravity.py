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
import re
from typing import Any

from ..errors import BridgeError
from ..models import AgentCapabilities, AgentEvent, FailureKind, RunOutcome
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
from ..processes.windows import ResolvedExecutable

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

    def describe_enforcement(self, profile: str) -> dict[str, str]:
        base = super().describe_enforcement(profile)
        if profile == "restricted_exec" and profile not in self.config.permission_args:
            base["os"] = (
                "agy terminal sandbox (--sandbox)" if self.os_sandbox_supported() else
                "NONE: this Windows build has no agy terminal sandbox (needs Windows 11 24H2); allow-listed commands run "
                "WITHOUT OS isolation because allow_unsandboxed_exec = true"
            )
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

    @staticmethod
    def os_sandbox_supported() -> bool:
        """agy 1.5.22: "sandboxing on Windows requires Windows 11 24H2 or later" (build 26100)."""
        import sys

        if sys.platform != "win32":
            return True
        return sys.getwindowsversion().build >= 26100

    def permission_args(self, profile: str) -> list[str]:
        if profile == "restricted_exec" and profile not in self.config.permission_args:
            if not self.os_sandbox_supported() and not self.config.options.get("allow_unsandboxed_exec", False):
                raise BridgeError(
                    "capability_not_supported",
                    "restricted_exec for Antigravity needs agy's terminal sandbox, which requires Windows 11 24H2+. "
                    "On this system allowed commands (python, node, ...) would run without OS isolation, and they can "
                    "execute arbitrary code. Use another worker for build/test tasks, or opt in explicitly with "
                    "[agents.<id>.options] allow_unsandboxed_exec = true.",
                )
            allow = []
            for pattern in self._exec_allow():
                allow += [f"command(regex:{pattern})", f"unsandboxed(regex:{pattern})"]
            settings = {"permissions": {"allow": allow}}
            return ["--mode", "accept-edits", "--sandbox", "--settings", json.dumps(settings, separators=(",", ":"))]
        return super().permission_args(profile)

    async def build_command(self, request: RunRequest, exe: ResolvedExecutable) -> CommandSpec:
        # No --disable-slash-commands: agy 1.5.22 warns that it makes --mode ineffective. Prompts
        # composed by AgentBridge always start with "#", and slash commands in stream-json input
        # end the session with an ERROR result instead of running.
        args = ["--input-format", "stream-json", "--output-format", "stream-json"]
        args += self.permission_args(request.permission_profile)
        model = request.model or self.config.model
        if model:
            args += ["--model", model]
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
