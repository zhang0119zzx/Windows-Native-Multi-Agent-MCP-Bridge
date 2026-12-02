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


class AntigravityAdapter(BaseAgentAdapter):
    adapter_name = "antigravity"
    default_executable = "agy"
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
        args = ["--input-format", "stream-json", "--output-format", "stream-json", "--disable-slash-commands"]
        args += self.permission_args(request.permission_profile)
        model = request.model or self.config.model
        if model:
            args += ["--model", model]
        if request.resume_session_id:
            args += ["--conversation", validate_session_id(request.resume_session_id)]
        args += list(self.config.extra_args)
        message = {"event": "user", "message": {"content": request.prompt}}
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
            if result.get("error"):
                state.errors.append(str(result["error"]))
                events.append(AgentEvent(event_type="agent.error", payload={"message": str(result["error"])}))
            return events
        state.unknown_types.add(str(event))
        return []

    def _step(self, step: dict[str, Any], state: ParseState) -> list[AgentEvent]:
        state.session_id = step.get("conversation_id") or state.session_id
        stype = step.get("step_type")
        done = step.get("state") == "DONE"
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
        if stype in ("user_input", "checkpoint", None):
            return []
        state.unknown_types.add(f"step:{stype}")
        return []

    def parse_stderr_line(self, line: str, state: ParseState) -> list[AgentEvent]:
        super().parse_stderr_line(line, state)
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
        if status not in (None, "SUCCESS") and not state.errors:
            state.errors.append(f"antigravity result status {status}")
        if status is None and exit_code == 0 and not state.errors:
            state.errors.append("agy exited without a result event")
        outcome = self.outcome_from_state(state, exit_code)
        if outcome.agent_status == "error" and outcome.failure_kind == FailureKind.PROCESS_ERROR:
            outcome.failure_kind = classify_error_text(outcome.error_message)
        return outcome
