"""Tencent CodeBuddy Code CLI adapter (``codebuddy -p --output-format stream-json``).

Installed with ``npm install -g @tencent-ai/codebuddy-code`` (``codebuddy.cmd`` shim). The CLI
bundled inside the WorkBuddy desktop app is the same program, but it is not logged in on its
own (WorkBuddy hands it credentials at spawn time), so AgentBridge uses the npm CLI and its own
login (``codebuddy`` -> ``/login``). Verified with 2.188.1 on Windows 10 21H2.

Output (Claude-Code-compatible stream-json, one object per line): ``system``/``init`` (with
``session_id``, ``permissionMode``, ``mcp_servers``), ``assistant`` / ``user`` messages whose
content blocks are ``text`` / ``thinking`` / ``tool_use`` / ``tool_result``, and a final
``result`` with ``subtype``, ``is_error``, ``errors`` and ``permission_denials``. The process
exits 0 even when the result is an error, so the conclusion comes from the ``result`` event.

Permissions (all verified on this machine):
* ``--tools`` limits the tool set the model is offered; ``--disallowedTools`` additionally denies
  command, network, sub-agent and collaboration tools (deny wins over the user's allow rules).
* ``--setting-sources user``: repository settings (hooks, allow rules) are not loaded;
  ``--strict-mcp-config``: no MCP servers, so a worker cannot reach AgentBridge.
* Headless mode refuses anything that needs approval.
* ``acceptEdits`` approves writes ANYWHERE on disk and path-scoped allow rules such as
  ``Write(./**)`` never match on Windows. So workspace_write runs in ``default`` mode and a
  PreToolUse hook (``codebuddy_guard.py``, passed with ``--settings``) approves only edits inside
  the worktree; everything else stays "needs approval" and is refused.
* CodeBuddy has no local OS sandbox on Windows (``--sandbox`` means Docker or E2B), so
  restricted_exec is not supported.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from ..errors import BridgeError
from ..models import AgentCapabilities, AgentEvent, FailureKind, QuotaInfo, RunOutcome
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
from .codebuddy_guard import ROOT_ENV

READ_TOOLS = ["Read", "Glob", "Grep"]
WRITE_TOOLS = ["Edit", "Write", "MultiEdit", "NotebookEdit"]
#: Denied in every generated profile, also when the user's own settings allow them.
DENIED_TOOLS = [
    "Bash", "PowerShell", "REPL", "Monitor", "ComputerUse", "DeferExecuteTool", "TaskStop", "TaskOutput",
    "Agent", "Task", "TeamCreate", "TeamDelete", "SendMessage", "SendUserMessage",
    "A2AGetAgentCard", "A2ASendMessage", "A2AGetTask", "A2ACancelTask",
    "MessageColleague", "SpeakInChannel", "ChannelTasks", "CreateColleague", "CreateChannel", "ListColleagues",
    "ManageChannel", "DeleteColleague", "ManageColleague",
    "WebFetch", "WebSearch", "LibraryUpload", "ImageGen", "VideoGen", "AudioTranscribe",
    "Skill", "SkillManage", "EnterWorktree", "LeaveWorktree", "LSP",
    "ListMcpResources", "ReadMcpResource", "WaitForMcpServers",
    "AskUserQuestion", "AskUserForStructuredInput",
]

#: Arguments that make CodeBuddy approve everything (``-y`` = ``--permission-mode bypassPermissions``).
_FULL_PERMISSION_ARGS = {
    "-y", "--dangerously-skip-permissions", "bypasspermissions", "fullaccess",
    "--permission-mode=bypasspermissions", "--permission-mode=fullaccess",
}
#: Environment variables that would widen what the worker may do; never passed to the worker.
_STRIPPED_ENV = ("CODEBUDDY_IS_SANDBOX",)

#: Observed with 2.188.1: "Permission to use Write has been denied ..." and
#: "PreToolUse:Write hook blocked this tool call: ..." (the AgentBridge guard).
_PERMISSION_TEXT = ("permission", "not allowed", "denied", "requires approval", "blocked", "refused")

#: Health-check login probe: one minimal model request with a one-line system prompt, the Read
#: tool only (``--tools`` cannot be empty through the .cmd shim), one turn, no MCP, no repository
#: settings, run in an empty directory.
PROBE_ARGS = [
    "-p", "--output-format", "stream-json", "--verbose", "--max-turns", "1",
    "--system-prompt", "Answer in one word.", "--tools", "Read", "--disallowedTools", ",".join(DENIED_TOOLS + WRITE_TOOLS),
    "--permission-mode", "default", "--setting-sources", "user", "--strict-mcp-config",
    "Reply with exactly: OK",
]
AUTH_PROBE_TTL = 3600
AUTH_PROBE_TIMEOUT = 60.0

GUARD_SCRIPT = Path(__file__).with_name("codebuddy_guard.py")
SETTINGS_NAME = "agentbridge-workspace-write.json"


def build_guard_settings(python: str, guard: Path) -> dict[str, Any]:
    """Settings file passed with --settings in workspace_write: one PreToolUse hook for edit tools.
    Forward slashes and double quotes work in the shells CodeBuddy uses for hooks (Git Bash, cmd)."""
    command = f'"{Path(python).as_posix()}" "{guard.as_posix()}"'
    return {"hooks": {"PreToolUse": [{
        "matcher": "|".join(WRITE_TOOLS),
        "hooks": [{"type": "command", "command": command}],
    }]}}


def _block_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_block_text(c) for c in content)
    if isinstance(content, dict):
        if content.get("type") == "text":
            return str(content.get("text") or "")
        return _block_text(content.get("content"))
    return ""


class CodeBuddyAdapter(BaseAgentAdapter):
    adapter_name = "codebuddy"
    default_executable = "codebuddy"
    fallback_executables = [r"%APPDATA%\npm\codebuddy.cmd"]
    default_permission_args: dict[str, list[str]] = {}  # see permission_args()
    enforcement = {
        "read_only": {
            "cli": "--tools Read,Glob,Grep; write, command, network, sub-agent and MCP tools denied (--disallowedTools, "
                   "wins over user allow rules); --setting-sources user; --strict-mcp-config; approvals refused in headless mode",
            "os": "none",
        },
        "workspace_write": {
            "cli": "--permission-mode default plus an AgentBridge PreToolUse hook that approves edits only inside the worktree "
                   "(not .git / .codebuddy); every other edit needs approval and is refused in headless mode; command, "
                   "network, sub-agent and MCP tools denied; --setting-sources user; --strict-mcp-config",
            "os": "none",
        },
        "restricted_exec": {
            "cli": "not supported",
            "os": "CodeBuddy has no local OS sandbox on Windows (--sandbox means Docker/E2B); tasks are refused",
        },
    }
    mcp_client = None  # supervisor registration format not added yet
    #: codebuddy --effort (verified with 2.188.1) and --autocompact, which is the closest thing to a
    #: context window: CodeBuddy has no switch for the model window itself, only the compaction
    #: threshold (clamped by the CLI to 100k–1M).
    effort_values = ("minimal", "low", "medium", "high", "xhigh", "max")
    context_window_range = (100_000, 1_000_000)
    context_window_note = ("CodeBuddy 只能设置自动压缩阈值（--autocompact，100k–1M），不是模型上下文窗口本身；"
                           "窗口仍由所选模型决定")

    def _context_window_args_template(self) -> list[str]:
        return ["--autocompact", "<tokens>"]

    def context_window_args(self, tokens: int) -> list[str]:
        return ["--autocompact", str(tokens)]

    def sandbox_info(self) -> dict[str, Any]:
        return {"available": False, "detail": "CodeBuddy has no local command sandbox on Windows; restricted_exec is refused"}

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            non_interactive=True,
            structured_output=True,
            session_resume=True,
            cancel=True,
            send_message=False,
            verified_on_this_machine=True,
            notes=[
                "headless via `codebuddy -p --output-format stream-json --verbose`, prompt on stdin",
                "resume via `--resume <session_id>`",
                "read_only / workspace_write only: commands are denied and there is no local OS sandbox",
                "workspace_write: edits approved by an AgentBridge hook only inside the worktree",
                "uses the npm CLI (@tencent-ai/codebuddy-code) and its own login; WorkBuddy's bundled CLI is not logged in by itself",
            ],
        )

    async def available_models(self, timeout: float = 40.0) -> list[dict[str, Any]]:
        """CodeBuddy has no "list models" command; its ``--help`` states the supported ids."""
        import re

        exe = self.resolve()
        if exe is None:
            raise BridgeError("cli_not_found", f"executable {self.executable_name!r} not found")
        code, out, err = await run_simple(exe, ["--help"], timeout=timeout)
        text = f"{out}\n{err}"
        match = re.search(r"Currently supported:\s*\(([^)]*)\)", text)
        if not match:
            raise BridgeError("agent_error", f"codebuddy --help did not list models (exit {code})")
        models = []
        for item in match.group(1).split(","):
            model_id = item.strip()
            if model_id and all(c.isalnum() or c in "._-" for c in model_id):
                models.append({"id": model_id, "label": None, "context_window": None,
                               "max_context_window": None, "note": None})
        if not models:
            raise BridgeError("agent_error", "codebuddy --help listed no usable model ids")
        return models

    # ------------------------------------------------------------------ health
    def _state_dir(self) -> Path:
        if self.bridge_config.data_dir:
            base = self.bridge_config.data_path
        else:
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AgentBridge"
        return base / "codebuddy"

    def _probe_cache_path(self) -> Path:
        return self._state_dir() / f"auth-probe-{self.agent_id}.json"

    def _cached_probe(self, exe: ResolvedExecutable) -> str | None:
        ttl = self.config.options.get("auth_probe_ttl_seconds", AUTH_PROBE_TTL)
        if not isinstance(ttl, (int, float)) or ttl <= 0:
            return None
        try:
            data = json.loads(self._probe_cache_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("executable") != exe.path:
            return None
        checked = data.get("checked_at")
        if not isinstance(checked, (int, float)) or not 0 <= time.time() - checked < ttl:
            return None
        minutes = int((time.time() - checked) // 60)
        return f"{data.get('detail')} (cached result from {minutes} min ago)"

    def _store_probe(self, exe: ResolvedExecutable, detail: str) -> None:
        path = self._probe_cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"executable": exe.path, "checked_at": time.time(), "detail": detail}), encoding="utf-8")
        except OSError:
            pass

    async def auth_status(self, exe: ResolvedExecutable, timeout: float) -> tuple[bool | None, str | None]:
        """CodeBuddy has no account/whoami command, so the probe is one minimal model request
        (verified with 2.188.1: ~3000 input tokens, a few output tokens). When not logged in the CLI
        fails before any model call. A successful result is cached for auth_probe_ttl_seconds."""
        if not self.config.options.get("auth_probe", True):
            return None, "login probe disabled (options.auth_probe = false)"
        cached = self._cached_probe(exe)
        if cached:
            return True, cached
        cwd = self._state_dir() / "probe"
        cwd.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        for name in _STRIPPED_ENV:
            env.pop(name, None)
        code, out, err = await run_simple(exe, PROBE_ARGS, cwd=cwd, env=env, timeout=max(timeout, AUTH_PROBE_TIMEOUT))
        if code is None:
            return None, "login probe (one minimal model request) timed out"
        state = self.new_state()
        for line in out.splitlines():
            self.parse_stdout_line(line, state)
        if not state.completed:
            return None, f"login probe ended without a result (exit {code}): {clip(err or out, 300)}"
        if not state.errors:
            usage = (state.usage or {}).get("usage") or {}
            detail = f"logged in (probe: one minimal model request, {usage.get('input_tokens', '?')} input tokens)"
            self._store_probe(exe, detail)
            return True, detail
        text = "; ".join(state.errors)
        kind = classify_error_text(text)
        if kind == FailureKind.AUTH_REQUIRED:
            return False, clip(text, 300)
        if kind == FailureKind.QUOTA_EXCEEDED:
            return True, f"logged in, but the model request failed: QUOTA EXHAUSTED? {clip(text, 300)}"
        return None, f"login probe failed: {clip(text, 300)}"

    async def quota_status(self, exe: ResolvedExecutable, timeout: float) -> QuotaInfo | None:
        # The CLI (2.188.1) has no command that reports credits. Its ACP method _codebuddy.ai/getUserInfo
        # returns the login token, so AgentBridge does not call it.
        return QuotaInfo(supported=False, note="CodeBuddy CLI 没有查询剩余额度的命令；请在 CodeBuddy / WorkBuddy 的账户页面查看")

    # ------------------------------------------------------------------ permissions
    def settings_path(self) -> Path:
        return self._state_dir() / SETTINGS_NAME

    def ensure_settings(self) -> Path:
        """Write the guard settings file (only when its content changed)."""
        path = self.settings_path()
        text = json.dumps(build_guard_settings(sys.executable, GUARD_SCRIPT), indent=2) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
        return path

    def _profile_args(self, profile: str) -> list[str]:
        if profile == "read_only":
            tools, denied, extra = READ_TOOLS, WRITE_TOOLS + DENIED_TOOLS, []
        elif profile == "workspace_write":
            tools, denied, extra = READ_TOOLS + WRITE_TOOLS, DENIED_TOOLS, ["--settings", str(self.settings_path())]
        else:
            raise BridgeError(
                "capability_not_supported",
                f"codebuddy adapter does not support permission profile {profile!r}: CodeBuddy has no local OS sandbox "
                "on Windows, so it cannot run build/test commands safely. Use Codex or Kiro for restricted_exec.",
            )
        return [
            "--permission-mode", "default",
            "--tools", ",".join(tools),
            "--disallowedTools", ",".join(denied),
            "--setting-sources", "user",
            "--strict-mcp-config",
            *extra,
        ]

    def _check_full_permission(self, args: list[str]) -> None:
        if self.bridge_config.security.allow_dangerous_flags:
            return
        bad = [a for a in args if a.lower() in _FULL_PERMISSION_ARGS]
        if bad:
            raise BridgeError(
                "dangerous_flags_forbidden",
                f"agent {self.agent_id!r} arguments contain CodeBuddy full-permission flags {bad}; set "
                "[security].allow_dangerous_flags = true only if you accept auto-approval of every tool call",
            )

    def permission_args(self, profile: str) -> list[str]:
        if profile in self.config.permission_args or profile == "custom":
            args = super().permission_args(profile)
        elif profile in ("read_only", "workspace_write", "restricted_exec"):
            args = self._profile_args(profile)
        else:
            raise BridgeError("capability_not_supported", f"codebuddy adapter has no mapping for permission profile {profile!r}")
        self._check_full_permission(args + list(self.config.extra_args))
        return args

    # ------------------------------------------------------------------ run
    async def build_command(self, request: RunRequest, exe: ResolvedExecutable) -> CommandSpec:
        args = ["-p", "--output-format", "stream-json", "--verbose"]
        perm = self.permission_args(request.permission_profile)
        if "--settings" in perm and request.permission_profile not in self.config.permission_args:
            self.ensure_settings()
        args += perm
        args += self.tuning_args_for(request)
        if request.resume_session_id:
            args += ["--resume", validate_session_id(request.resume_session_id)]
        args += list(self.config.extra_args)
        env = {
            # Background tasks would outlive the headless run (stdin closes after the prompt).
            "CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS": "1",
            # The only directory the workspace_write guard approves edits in.
            ROOT_ENV: str(request.cwd),
        }
        return CommandSpec(args=args, stdin=request.prompt.encode("utf-8"), env=env)

    def _base_env(self, request: RunRequest, spec: CommandSpec) -> dict[str, str]:
        env = super()._base_env(request, spec)
        for name in _STRIPPED_ENV:
            env.pop(name, None)
        env[ROOT_ENV] = str(request.cwd)  # never inherited or overridden by request.env
        return env

    # ------------------------------------------------------------------ parsing
    def new_state(self) -> ParseState:
        state = ParseState()
        state.extra.update(tools={}, denials=[])
        return state

    def parse_stdout_line(self, line: str, state: ParseState) -> list[AgentEvent]:
        obj = parse_json_line(line)
        if obj is None:
            return []
        if isinstance(obj.get("session_id"), str) and obj["session_id"]:
            state.session_id = obj["session_id"]
        typ = obj.get("type")
        if typ == "system":
            if obj.get("subtype") == "init":
                mode = obj.get("permissionMode")
                state.extra["permission_mode"] = mode
                if mode == "bypassPermissions":
                    state.warnings.append("codebuddy reported permissionMode=bypassPermissions")
                if obj.get("mcp_servers"):
                    state.warnings.append(f"codebuddy loaded MCP servers: {obj['mcp_servers']}")
            return []
        if typ == "assistant":
            return self._assistant(obj.get("message") or {}, state)
        if typ == "user":
            return self._user(obj.get("message") or {}, state)
        if typ == "result":
            return self._result(obj, state)
        if typ in ("stream_event", "file-history-snapshot"):
            return []
        state.unknown_types.add(str(typ))
        return []

    def _assistant(self, message: dict[str, Any], state: ParseState) -> list[AgentEvent]:
        events: list[AgentEvent] = []
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and str(block.get("text") or "").strip():
                state.messages.append(block["text"])
                events.append(AgentEvent(event_type="agent.message", payload={"text": block["text"]}))
            elif btype == "tool_use":
                state.extra["tools"][block.get("id")] = block.get("name")
                events.append(AgentEvent(event_type="agent.tool_call", payload={
                    "tool": block.get("name"), "input": clip(json.dumps(block.get("input"), ensure_ascii=False), 800),
                }))
            elif btype not in ("thinking", "redacted_thinking", "text"):
                state.unknown_types.add(f"assistant:{btype}")
        return events

    def _user(self, message: dict[str, Any], state: ParseState) -> list[AgentEvent]:
        events: list[AgentEvent] = []
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tool = state.extra["tools"].get(block.get("tool_use_id"))
            output = _block_text(block.get("content"))
            is_error = bool(block.get("is_error"))
            events.append(AgentEvent(event_type="agent.tool_result", payload={
                "tool": tool, "status": "failed" if is_error else "completed", "output": clip(output, 2000),
            }))
            if is_error and any(word in output.lower() for word in _PERMISSION_TEXT):
                detail = {"tool": tool, "detail": clip(output, 400)}
                state.extra["denials"].append(detail)
                events.append(AgentEvent(event_type="agent.permission_required", payload=detail))
        return events

    def _result(self, obj: dict[str, Any], state: ParseState) -> list[AgentEvent]:
        state.completed = True
        subtype = obj.get("subtype")
        state.extra["result_subtype"] = subtype
        state.extra["is_error"] = bool(obj.get("is_error"))
        if isinstance(obj.get("result"), str) and obj["result"].strip():
            state.final_text = obj["result"]
        state.usage = {k: obj.get(k) for k in ("usage", "total_cost_usd", "num_turns", "duration_ms") if obj.get(k) is not None} or None
        events = [AgentEvent(event_type="agent.usage", payload={"usage": state.usage})] if state.usage else []
        if state.extra["is_error"] or subtype not in (None, "success"):
            errors = [str(e) for e in (obj.get("errors") or []) if e] or [f"codebuddy result {subtype}"]
            for message in errors:
                if message not in state.errors:
                    state.errors.append(message)
                    events.append(AgentEvent(event_type="agent.error", payload={"message": clip(message, 1000)}))
        denied = [d for d in (obj.get("permission_denials") or []) if isinstance(d, dict)]
        state.extra["permission_denials"] = denied
        for item in denied:
            events.append(AgentEvent(event_type="agent.permission_required", payload={
                "tool": item.get("tool_name"), "input": clip(json.dumps(item.get("tool_input"), ensure_ascii=False), 400),
                "outcome": "auto-denied (headless)",
            }))
        return events

    def finalize(self, state: ParseState, exit_code: int | None) -> RunOutcome:
        subtype = state.extra.get("result_subtype")
        reported = f"result:{subtype}" if subtype else None
        if not state.completed and exit_code == 0 and not state.errors:
            state.errors.append("codebuddy exited without a result event")
        denied = state.extra.get("permission_denials") or []
        names = sorted({str(d.get("tool_name")) for d in denied})
        if denied and not state.errors:
            if not (state.final_text or "").strip() and not state.messages:
                return RunOutcome(
                    agent_status="error", session_id=state.session_id, usage=state.usage, agent_reported=reported,
                    failure_kind=FailureKind.PERMISSION_DENIED,
                    error_message=f"codebuddy stopped without output after headless mode refused: {names}",
                )
            state.warnings.append(f"headless mode refused these tool calls: {names}")
        elif state.extra.get("denials"):
            state.warnings.append(f"{len(state.extra['denials'])} tool call(s) were refused by the worker's permission policy")
        outcome = self.outcome_from_state(state, exit_code)
        outcome.agent_reported = reported
        if outcome.agent_status == "error" and outcome.failure_kind in (FailureKind.PROCESS_ERROR, FailureKind.AGENT_ERROR):
            outcome.failure_kind = classify_error_text(" ".join(state.errors) or outcome.error_message)
        return outcome


__all__ = ["CodeBuddyAdapter"]
