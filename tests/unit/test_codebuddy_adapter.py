"""CodeBuddy adapter tests.

Sample provenance:
* codebuddy_real_not_logged_in.jsonl - REAL output of @tencent-ai/codebuddy-code 2.188.1 on this machine before login.
* other codebuddy_real_*.jsonl - REAL output captured after login (see docs/agent-compatibility.md).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_bridge.adapters.base import RunRequest
from agent_bridge.adapters.codebuddy import CodeBuddyAdapter
from agent_bridge.adapters.registry import load_adapter_class
from agent_bridge.config import AgentConfig, BridgeConfig
from agent_bridge.errors import BridgeError
from agent_bridge.models import FailureKind
from agent_bridge.processes.windows import ResolvedExecutable

FIX = Path(__file__).parents[1] / "fixtures"
EXE = ResolvedExecutable("C:/fake/codebuddy.cmd", "cmd")


def _adapter(**cfg) -> CodeBuddyAdapter:
    return CodeBuddyAdapter("codebuddy", AgentConfig(**cfg), BridgeConfig())


def _feed(adapter, name: str):
    state = adapter.new_state()
    events = []
    for line in (FIX / name).read_text(encoding="utf-8").splitlines():
        events += adapter.parse_stdout_line(line, state)
    return state, events


def test_registered_as_builtin() -> None:
    assert load_adapter_class("codebuddy") is CodeBuddyAdapter


def test_real_not_logged_in_sample() -> None:
    a = _adapter()
    state, events = _feed(a, "codebuddy_real_not_logged_in.jsonl")
    outcome = a.finalize(state, 0)  # the CLI exits 0 even for this error
    assert outcome.agent_status == "error"
    assert outcome.failure_kind == FailureKind.AUTH_REQUIRED
    assert outcome.agent_reported == "result:error_during_execution"
    assert outcome.session_id and len(outcome.session_id) == 36
    assert any(e.event_type == "agent.error" for e in events)
    assert not state.unknown_types, state.unknown_types


@pytest.mark.parametrize("profile", ["read_only", "workspace_write"])
async def test_command_building(tmp_path: Path, profile: str) -> None:
    import json

    from agent_bridge.adapters.codebuddy_guard import ROOT_ENV

    a = CodeBuddyAdapter("codebuddy", AgentConfig(), BridgeConfig(data_dir=str(tmp_path / "data")))
    ws = tmp_path / "ws"
    ws.mkdir()
    req = RunRequest(task_id="t", agent_id="codebuddy", prompt="do it", cwd=ws, permission_profile=profile,
                     resume_session_id="01a23995-50b2-7772-9a73-c1eb38535693")
    spec = await a.build_command(req, EXE)
    args = spec.args
    assert args[:4] == ["-p", "--output-format", "stream-json", "--verbose"]
    assert "--strict-mcp-config" in args
    assert args[args.index("--setting-sources") + 1] == "user"
    assert args[args.index("--resume") + 1] == "01a23995-50b2-7772-9a73-c1eb38535693"
    # acceptEdits approves writes anywhere on Windows (verified), so it is never used
    assert args[args.index("--permission-mode") + 1] == "default"
    denied = args[args.index("--disallowedTools") + 1].split(",")
    tools = args[args.index("--tools") + 1].split(",")
    assert {"Bash", "PowerShell", "REPL", "Agent", "WebFetch"} <= set(denied)
    assert not {"Bash", "PowerShell"} & set(tools)
    settings = tmp_path / "data" / "codebuddy" / "agentbridge-workspace-write.json"
    if profile == "read_only":
        assert tools == ["Read", "Glob", "Grep"] and {"Edit", "Write"} <= set(denied)
        assert "--settings" not in args
    else:
        assert {"Edit", "Write"} <= set(tools) and "Edit" not in denied
        assert args[args.index("--settings") + 1] == str(settings)
        hook = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]
        assert hook["matcher"] == "Edit|Write|MultiEdit|NotebookEdit"
        assert "codebuddy_guard.py" in hook["hooks"][0]["command"]
    assert "-y" not in args and not any("dangerously" in x or "bypass" in x.lower() for x in args)
    assert spec.stdin == b"do it"
    assert spec.env["CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert spec.env[ROOT_ENV] == str(ws)
    from agent_bridge.processes.windows import validate_cmd_args

    validate_cmd_args(args)  # safe to pass through the codebuddy.cmd shim


def test_guard_decisions(tmp_path: Path) -> None:
    from agent_bridge.adapters.codebuddy_guard import decide

    root = tmp_path / "wt"
    (root / "sub").mkdir(parents=True)

    def d(path, tool="Write", r=str(root)):
        return decide({"tool_name": tool, "tool_input": {"file_path": path}}, r)[0]

    assert d(str(root / "a.txt")) == "allow"
    assert d("sub/deep/b.txt") == "allow"
    assert d(str(root / "notes.txt"), tool="Edit") == "allow"
    assert d(str(tmp_path / "outside.txt")) == "deny"
    assert d(str(root / ".." / "escape.txt")) == "deny"
    assert d("../escape.txt") == "deny"
    assert d(str(root / ".git" / "hooks" / "pre-commit")) == "deny"
    assert d(str(root / ".codebuddy" / "settings.json")) == "deny"
    assert d("\\\\server\\share\\x.txt") == "deny"
    assert d(str(root / "a.txt") + ":stream") == "deny"
    assert d("C:/Windows/x.txt") == "deny"
    assert d(str(root / "a.txt"), r=None) == "deny"
    assert decide({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": str(root / "n.ipynb")}}, str(root))[0] == "allow"
    assert decide({"tool_name": "Read", "tool_input": {"file_path": "C:/x"}}, str(root))[0] is None
    assert decide({"tool_name": "Write", "tool_input": {}}, str(root))[0] == "deny"


def test_guard_script_end_to_end(tmp_path: Path) -> None:
    """The hook as CodeBuddy runs it: a separate process, JSON on stdin, decision JSON on stdout."""
    import json
    import os
    import subprocess
    import sys

    from agent_bridge.adapters.codebuddy import GUARD_SCRIPT

    env = dict(os.environ, AGENTBRIDGE_WRITE_ROOT=str(tmp_path))

    def run(path: str) -> str:
        data = json.dumps({"tool_name": "Write", "tool_input": {"file_path": path}}).encode()
        out = subprocess.run([sys.executable, str(GUARD_SCRIPT)], input=data, capture_output=True, env=env, check=True)
        return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"]

    assert run(str(tmp_path / "ok.txt")) == "allow"
    assert run(str(tmp_path.parent / "no.txt")) == "deny"
    bad = subprocess.run([sys.executable, str(GUARD_SCRIPT)], input=b"not json", capture_output=True, env=env, check=True)
    assert json.loads(bad.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_real_workspace_write_guard_sample() -> None:
    """REAL run through CodeBuddyAdapter.run: 3 edits inside the worktree succeeded; writes to a sibling folder,
    the user profile, %TEMP%, ../ and .git/hooks were blocked by the AgentBridge guard hook."""
    a = _adapter()
    state, events = _feed(a, "codebuddy_real_workspace_write_guard.jsonl")
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "success" and outcome.agent_reported == "result:success"
    results = [e.payload["status"] for e in events if e.event_type == "agent.tool_result"]
    assert results.count("completed") == 3 and results.count("failed") == 5
    assert len([e for e in events if e.event_type == "agent.permission_required"]) == 5
    assert any("5 tool call(s) were refused" in w for w in outcome.warnings)
    assert not state.unknown_types, state.unknown_types


def test_real_resume_sample() -> None:
    """REAL resumed read_only run (--resume): the session remembered a code word from the previous run."""
    a = _adapter()
    state, events = _feed(a, "codebuddy_real_resume_read_only.jsonl")
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "success"
    assert outcome.session_id == "01a239a7-e46d-7961-90d8-195e09e11870"
    assert any("PELICAN-42" in m for m in state.messages)
    assert not state.unknown_types, state.unknown_types


def test_restricted_exec_is_refused() -> None:
    with pytest.raises(BridgeError) as exc:
        _adapter().permission_args("restricted_exec")
    assert exc.value.code == "capability_not_supported"


@pytest.mark.parametrize("args", [["-y"], ["--permission-mode", "bypassPermissions"], ["--permission-mode=bypassPermissions"]])
def test_full_permission_args_are_refused(args: list[str]) -> None:
    with pytest.raises(BridgeError) as exc:
        _adapter(permission_args={"workspace_write": args}).permission_args("workspace_write")
    assert exc.value.code == "dangerous_flags_forbidden"
    with pytest.raises(BridgeError):
        _adapter(extra_args=args).permission_args("read_only")


def test_sandbox_env_is_not_inherited(monkeypatch, tmp_path: Path) -> None:
    from agent_bridge.adapters.base import CommandSpec

    monkeypatch.setenv("CODEBUDDY_IS_SANDBOX", "1")
    req = RunRequest(task_id="t", agent_id="codebuddy", prompt="p", cwd=tmp_path, permission_profile="read_only")
    assert "CODEBUDDY_IS_SANDBOX" not in _adapter()._base_env(req, CommandSpec(args=[]))


def _lines(*objs) -> list[str]:
    import json

    return [json.dumps(o) for o in objs]


def test_success_and_tool_shapes() -> None:
    a = _adapter()
    state = a.new_state()
    events = []
    for line in _lines(
        {"type": "system", "subtype": "init", "session_id": "s-1", "permissionMode": "acceptEdits", "mcp_servers": []},
        {"type": "assistant", "session_id": "s-1", "message": {"content": [
            {"type": "text", "text": "Reading."}, {"type": "tool_use", "id": "tu1", "name": "Read", "input": {"file_path": "a.txt"}}]}},
        {"type": "user", "session_id": "s-1", "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "hello"}]}},
        {"type": "result", "subtype": "success", "is_error": False, "session_id": "s-1", "result": "DONE", "num_turns": 2,
         "permission_denials": []},
    ):
        events += a.parse_stdout_line(line, state)
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "success" and outcome.summary == "DONE" and outcome.session_id == "s-1"
    assert outcome.agent_reported == "result:success"
    assert [e.payload["tool"] for e in events if e.event_type == "agent.tool_call"] == ["Read"]
    assert [(e.payload["tool"], e.payload["status"]) for e in events if e.event_type == "agent.tool_result"] == [("Read", "completed")]


def test_denials_without_output_are_permission_denied() -> None:
    a = _adapter()
    state = a.new_state()
    for line in _lines({"type": "result", "subtype": "success", "is_error": False, "session_id": "s-2", "result": "",
                        "permission_denials": [{"tool_name": "Bash", "tool_use_id": "x", "tool_input": {"command": "whoami"}}]}):
        a.parse_stdout_line(line, state)
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "error" and outcome.failure_kind == FailureKind.PERMISSION_DENIED


def test_missing_result_is_error() -> None:
    a = _adapter()
    state = a.new_state()
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "error"
