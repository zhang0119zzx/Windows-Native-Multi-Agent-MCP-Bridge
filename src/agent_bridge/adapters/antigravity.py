"""Google Antigravity CLI adapter (``agy`` headless, stream-json in and out).

Built from the official headless documentation (https://antigravity.google/docs/cli/headless/):
``--input-format stream-json --output-format stream-json`` reads one JSON user message per
line from stdin; closing stdin ends the session after the current turn. Output events are
``init`` / ``step_update`` / ``result``. NOT yet verified on this machine (agy not installed).
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..models import AgentCapabilities, AgentEvent, FailureKind, RunOutcome
from .base import (
    BaseAgentAdapter,
    CommandSpec,
    ParseState,
    RunRequest,
    classify_error_text,
    clip,
    parse_json_line,
    validate_session_id,
)
from ..processes.windows import ResolvedExecutable

_PERMISSION_NOTICE = re.compile(r"permission|approval|not allowed|denied|soft-den", re.IGNORECASE)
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
}


class AntigravityAdapter(BaseAgentAdapter):
    adapter_name = "antigravity"
    default_executable = "agy"
    fallback_executables = [r"%LOCALAPPDATA%\agy\bin\agy.exe"]
    default_permission_args = {
        "read_only": ["--mode", "plan"],
        "workspace_write": ["--mode", "accept-edits"],
        "restricted_exec": ["--mode", "auto", "--sandbox"],
    }
    enforcement = {
        "read_only": {
            "cli": "--mode plan; actions needing approval are soft-denied in headless mode",
            "os": "none",
        },
        "workspace_write": {
            "cli": "--mode accept-edits: workspace file edits auto-approved, commands and outside-workspace writes soft-denied",
            "os": "none",
        },
        "restricted_exec": {
            "cli": "--mode auto: sandboxed or safe commands run automatically, risky ones soft-denied",
            "os": "Antigravity terminal sandbox (--sandbox; no effect if unavailable on this machine)",
        },
    }

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            non_interactive=True,
            structured_output=True,
            session_resume=True,
            cancel=True,
            send_message=False,
            verified_on_this_machine=False,
            notes=[
                "headless via `agy --input-format stream-json --output-format stream-json`",
                "resume via `--conversation <conversation_id>` (documented, unverified)",
                "multi-turn stdin streaming could support send_message; planned for Phase 2",
            ],
        )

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
        # The default argument mapping of these profiles leaves shell commands unapproved, and agy 1.5.22
        # ends the turn silently after a denied command. Tell the worker up front (skipped when the
        # user maps the profile to custom args, e.g. --settings with command(...) allow rules).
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
