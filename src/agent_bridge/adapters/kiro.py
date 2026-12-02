"""Kiro CLI adapter (``kiro-cli chat --v3 --no-interactive --output-format stream-json``).

Built from the official headless documentation (https://kiro.dev/docs/cli/headless/).
NOT yet verified on this machine: kiro-cli is not installed and Kiro CLI officially lists
Windows 11 as its Windows requirement. The stream-json event schema is only partly documented
(``runError``), so parsing is deliberately tolerant and unknown event types are reported back
as warnings to make real-CLI verification easy.
"""

from __future__ import annotations

from typing import Any

from ..models import AgentCapabilities, AgentEvent, FailureKind, RunOutcome
from ..processes.windows import ResolvedExecutable, run_simple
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

_SESSION_KEYS = ("sessionId", "session_id", "conversationId", "conversation_id")


def _find_session(obj: Any, depth: int = 0) -> str | None:
    if depth > 3 or not isinstance(obj, dict):
        return None
    for key in _SESSION_KEYS:
        value = obj.get(key)
        if isinstance(value, str) and value:
            return value
    for value in obj.values():
        if isinstance(value, dict):
            found = _find_session(value, depth + 1)
            if found:
                return found
    return None


def _extract_text(data: Any) -> str | None:
    if isinstance(data, str):
        return data
    if not isinstance(data, dict):
        return None
    for key in ("text", "delta", "content", "message", "response"):
        value = data.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            parts = [p.get("text", "") for p in value if isinstance(p, dict)]
            if any(parts):
                return "".join(parts)
        if isinstance(value, dict):
            nested = _extract_text(value)
            if nested:
                return nested
    return None


class KiroAdapter(BaseAgentAdapter):
    adapter_name = "kiro"
    default_executable = "kiro-cli"
    fallback_executables = [r"%LOCALAPPDATA%\Kiro-Cli\kiro-cli.exe", r"%ProgramFiles%\Kiro-Cli\kiro-cli.exe"]
    default_permission_args = {
        "read_only": ["--trust-tools=read,grep,glob"],
        "workspace_write": ["--trust-tools=read,grep,glob,write"],
        "restricted_exec": ["--trust-tools=read,grep,glob,write,shell", "--sandbox"],
    }
    enforcement = {
        "read_only": {
            "cli": "only read/grep/glob are trusted; other tool calls are denied in --no-interactive mode",
            "os": "none (trusted tools may read outside the worktree)",
        },
        "workspace_write": {
            "cli": "read/grep/glob/write trusted; shell denied",
            "os": "none: a trusted write tool can write outside the worktree, so allowed_paths is guidance + audit only",
        },
        "restricted_exec": {
            "cli": "read/grep/glob/write/shell trusted; --sandbox makes the run fail if the local command sandbox cannot start",
            "os": "Kiro local command sandbox covers shell commands only (built-in file tools run outside it); "
                  "on Windows it needs a one-time administrator `/sandbox setup` (unverified on this machine)",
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
                "headless via `kiro-cli chat --v3 --no-interactive --output-format stream-json`, prompt on stdin",
                "resume via `--resume-id <session_id>` (documented, unverified)",
                "ACP (`kiro-cli acp`) would enable mid-run input; planned for Phase 2",
            ],
        )

    async def auth_status(self, exe: ResolvedExecutable, timeout: float) -> tuple[bool | None, str | None]:
        code, _out, err = await run_simple(exe, ["whoami"], timeout=timeout)
        if code == 0:
            return True, "logged in (kiro-cli whoami)"
        if code is None:
            return None, "`kiro-cli whoami` timed out"
        return False, (err[:200] if err else "not logged in (run `kiro-cli login`)")

    async def build_command(self, request: RunRequest, exe: ResolvedExecutable) -> CommandSpec:
        args = ["chat", "--v3", "--no-interactive", "--output-format", "stream-json"]
        args += self.permission_args(request.permission_profile)
        agent = self.config.options.get("agent")
        if agent:
            args += ["--agent", str(agent)]
        model = request.model or self.config.model
        if model:
            args += ["--model", model]
        if request.resume_session_id:
            args += ["--resume-id", validate_session_id(request.resume_session_id)]
        args += list(self.config.extra_args)
        return CommandSpec(args=args, stdin=request.prompt.encode("utf-8"))

    def new_state(self) -> ParseState:
        state = ParseState()
        state.extra["chunks"] = []
        return state

    def parse_stdout_line(self, line: str, state: ParseState) -> list[AgentEvent]:
        obj = parse_json_line(line)
        if obj is None:
            return []
        typ = str(obj.get("type") or obj.get("event") or obj.get("kind") or "")
        data = obj.get("data") if isinstance(obj.get("data"), dict) else obj
        state.session_id = _find_session(obj) or state.session_id
        low = typ.lower()
        if low == "runerror":
            message = str(data.get("message") or "kiro run failed")
            state.errors.append(message)
            state.extra["error_type"] = f"{data.get('errorType', '')} {data.get('retryErrorType', '')}".strip()
            state.agent_status = "error"
            return [AgentEvent(event_type="agent.error", payload={"message": message, "stage": data.get("stage"), "error_type": state.extra["error_type"] or None})]
        if "interrupt" in low:
            state.agent_status = "interrupted"
            return [AgentEvent(event_type="agent.warning", payload={"message": "run interrupted", "raw_type": typ})]
        if "permission" in low or "approval" in low:
            return [AgentEvent(event_type="agent.permission_required", payload={"raw_type": typ, "detail": clip(_extract_text(data), 500)})]
        if "tool" in low:
            name = data.get("name") or data.get("toolName") or data.get("tool") or data.get("title")
            if any(k in low for k in ("result", "update", "end", "complete")):
                return [AgentEvent(event_type="agent.tool_result", payload={"tool": name, "status": data.get("status"), "raw_type": typ})]
            return [AgentEvent(event_type="agent.tool_call", payload={"tool": name, "raw_type": typ})]
        if any(k in low for k in ("message", "text", "chunk", "content", "assistant", "response")):
            text = _extract_text(data)
            if text:
                if "chunk" in low or "delta" in low:
                    state.extra["chunks"].append(text)
                else:
                    state.messages.append(text)
                    return [AgentEvent(event_type="agent.message", payload={"text": text})]
            return []
        if any(k in low for k in ("end", "complete", "result", "done", "finish", "stop")):
            state.completed = True
            text = _extract_text(data)
            if text:
                state.final_text = text
            return []
        if "usage" in low or "metadata" in low:
            state.usage = data if isinstance(data, dict) else None
            return [AgentEvent(event_type="agent.usage", payload={"usage": state.usage})]
        state.unknown_types.add(typ or "<no type>")
        return []

    def finalize(self, state: ParseState, exit_code: int | None) -> RunOutcome:
        chunks = "".join(state.extra.get("chunks", []))
        if chunks and not state.final_text:
            state.final_text = chunks
        if state.agent_status == "interrupted":
            return RunOutcome(agent_status="interrupted", session_id=state.session_id, summary=state.final_text,
                              failure_kind=FailureKind.INTERRUPTED, error_message="kiro run was interrupted")
        outcome = self.outcome_from_state(state, exit_code)
        if outcome.agent_status == "error" and state.extra.get("error_type"):
            kind = classify_error_text(state.extra["error_type"])
            if kind != FailureKind.AGENT_ERROR:
                outcome.failure_kind = kind
        return outcome
