"""MOCK adapter for tests. Lives outside the package on purpose: it is loaded through
``adapter = "fake_adapter:FakeAdapter"`` (or ``register_adapter``), proving that a new
adapter needs no change to the scheduler or the MCP tools."""

from __future__ import annotations

import sys
from pathlib import Path

from agent_bridge.adapters.base import BaseAgentAdapter, CommandSpec, ParseState, RunRequest, parse_json_line
from agent_bridge.models import AgentCapabilities, AgentEvent, RunOutcome
from agent_bridge.processes.windows import ResolvedExecutable

FAKE_CLI = str(Path(__file__).with_name("fake_agent_cli.py"))


class FakeAdapter(BaseAgentAdapter):
    adapter_name = "fake"
    default_executable = sys.executable
    default_permission_args = {"read_only": ["--ro"], "workspace_write": ["--rw"], "restricted_exec": ["--rx"]}

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(session_resume=True, notes=["MOCK test double, not a real agent"])

    async def build_command(self, request: RunRequest, exe: ResolvedExecutable) -> CommandSpec:
        args = ["-X", "utf8", FAKE_CLI, *self.permission_args(request.permission_profile)]
        if request.resume_session_id:
            args += ["--resume", request.resume_session_id]
        args += list(self.config.extra_args)
        return CommandSpec(args=args, stdin=request.prompt.encode("utf-8"))

    def parse_stdout_line(self, line: str, state: ParseState) -> list[AgentEvent]:
        obj = parse_json_line(line)
        if not obj:
            return []
        kind = obj.get("type")
        if kind == "session":
            state.session_id = obj["id"]
        elif kind == "message":
            state.messages.append(obj["text"])
            return [AgentEvent(event_type="agent.message", payload={"text": obj["text"]})]
        elif kind in ("tool", "child"):
            return [AgentEvent(event_type="agent.tool_call", payload=obj)]
        elif kind == "argv":
            state.extra["argv"] = obj["args"]
        elif kind == "error":
            state.errors.append(obj["message"])
            return [AgentEvent(event_type="agent.error", payload={"message": obj["message"]})]
        elif kind == "done":
            state.completed = True
        else:
            state.unknown_types.add(str(kind))
        return []

    def finalize(self, state: ParseState, exit_code: int | None) -> RunOutcome:
        if exit_code == 0 and not state.completed and not state.errors:
            state.errors.append("fake agent exited without done event")
        return self.outcome_from_state(state, exit_code)

    async def available_models(self, timeout: float = 40.0) -> list[dict]:
        """MOCK model catalog: lets the Manager's picker be tested without a real CLI."""
        return [
            {"id": "fake-model-a", "label": "Fake Model A", "context_window": 100_000,
             "max_context_window": None, "note": "MOCK"},
            {"id": "fake-model-b", "label": "Fake Model B", "context_window": 200_000,
             "max_context_window": None, "note": None},
        ]


class TunedFakeAdapter(FakeAdapter):
    """MOCK adapter that declares the model-tuning knobs, so tests can prove the values reach the CLI."""

    adapter_name = "fake-tuned"
    effort_values = ("low", "high")
    context_window_range = (10_000, 200_000)

    def context_window_args(self, tokens: int) -> list[str]:
        return ["--context-window", str(tokens)]

    async def build_command(self, request: RunRequest, exe: ResolvedExecutable) -> CommandSpec:
        spec = await super().build_command(request, exe)
        # appended after the permission args: the fake CLI echoes the whole argv as one event
        return CommandSpec(args=[*spec.args, *self.tuning_args_for(request)], stdin=spec.stdin, env=spec.env)
