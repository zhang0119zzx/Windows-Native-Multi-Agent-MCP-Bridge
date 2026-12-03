"""Adapter parsing and command-building tests.

Sample provenance (kept explicit so Mock and real results are never confused):
* codex_real_quota_exhausted.jsonl - REAL output captured from codex-cli 0.171.0-alpha on this machine.
* Codex success-path events below - shapes from the Codex exec JSONL documentation (not yet captured live).
* antigravity_docs_stream.jsonl - copied from the official Antigravity headless docs (agy not installed).
* Kiro runError line - shape from the official Kiro headless docs (kiro-cli not installed).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_bridge.adapters.antigravity import AntigravityAdapter
from agent_bridge.adapters.base import RunRequest, classify_error_text
from agent_bridge.adapters.codex import CodexAdapter
from agent_bridge.adapters.kiro import KiroAdapter
from agent_bridge.adapters.registry import AgentRegistry, load_adapter_class, register_adapter
from agent_bridge.config import AgentConfig, BridgeConfig
from agent_bridge.errors import BridgeError
from agent_bridge.models import FailureKind
from agent_bridge.processes.windows import ResolvedExecutable

FIX = Path(__file__).parents[1] / "fixtures"
EXE = ResolvedExecutable("C:/fake/agent.exe", "exe")


def _adapter(cls, **cfg):
    return cls("x", AgentConfig(**cfg), BridgeConfig())


def _feed(adapter, lines):
    state = adapter.new_state()
    events = []
    for line in lines:
        events += adapter.parse_stdout_line(line, state)
    return state, events


def test_codex_real_quota_sample_is_classified() -> None:
    a = _adapter(CodexAdapter)
    lines = (FIX / "codex_real_quota_exhausted.jsonl").read_text(encoding="utf-8").splitlines()
    state, events = _feed(a, lines)
    assert state.session_id and len(state.session_id) == 36
    assert any(e.event_type == "agent.error" for e in events)
    outcome = a.finalize(state, 1)
    assert outcome.agent_status == "error"
    assert outcome.failure_kind == FailureKind.QUOTA_EXCEEDED
    assert "usage limit" in outcome.error_message


def test_codex_success_shapes() -> None:
    a = _adapter(CodexAdapter)
    lines = [
        {"type": "thread.started", "thread_id": "0199a213-81c0-7800-8aa1-bbab2a035a53"},
        {"type": "turn.started"},
        {"type": "item.started", "item": {"id": "i1", "type": "command_execution", "command": "pytest -q", "status": "in_progress"}},
        {"type": "item.completed", "item": {"id": "i1", "type": "command_execution", "command": "pytest -q", "aggregated_output": "3 passed", "exit_code": 0, "status": "completed"}},
        {"type": "item.completed", "item": {"id": "i2", "type": "file_change", "changes": [{"path": "a.py", "kind": "update"}], "status": "completed"}},
        {"type": "item.completed", "item": {"id": "i3", "type": "agent_message", "text": "Done. Tests pass."}},
        {"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 5}},
    ]
    state, events = _feed(a, [json.dumps(x) for x in lines])
    kinds = [e.event_type for e in events]
    assert kinds == ["agent.tool_call", "agent.tool_result", "agent.tool_result", "agent.message", "agent.usage"]
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "success" and outcome.summary == "Done. Tests pass."
    assert outcome.session_id == "0199a213-81c0-7800-8aa1-bbab2a035a53"


def test_codex_exit_zero_without_turn_completed_is_error() -> None:
    a = _adapter(CodexAdapter)
    state, _ = _feed(a, ['{"type":"thread.started","thread_id":"abc"}'])
    assert a.finalize(state, 0).agent_status == "error"


async def test_codex_command_building(monkeypatch) -> None:
    a = _adapter(CodexAdapter, model="gpt-x")

    async def fake_guard(_exe, _cwd=None):
        return ["-c", "mcp_servers.agent-bridge.enabled=false"]

    monkeypatch.setattr(a, "_recursion_guard_args", fake_guard)
    req = RunRequest(task_id="t", agent_id="x", prompt="中文 prompt", cwd=Path("D:/w s"), permission_profile="read_only")
    spec = await a.build_command(req, EXE)
    assert spec.args[:2] == ["exec", "--json"] and spec.args[-1] == "-"
    assert "sandbox_mode=read-only" in spec.args and "approval_policy=never" in spec.args
    assert ["-m", "gpt-x"] == spec.args[spec.args.index("-m"):spec.args.index("-m") + 2]
    assert "mcp_servers.agent-bridge.enabled=false" in spec.args
    assert spec.stdin == "中文 prompt".encode()
    assert not any("dangerously" in x for x in spec.args)
    req.resume_session_id = "0199a213-81c0-7800-8aa1-bbab2a035a53"
    req.permission_profile = "workspace_write"
    spec = await a.build_command(req, EXE)
    assert spec.args[:4] == ["exec", "resume", "0199a213-81c0-7800-8aa1-bbab2a035a53", "--json"]
    assert "sandbox_mode=workspace-write" in spec.args
    req.resume_session_id = "--dangerously-bypass-approvals-and-sandbox"
    with pytest.raises(BridgeError):
        await a.build_command(req, EXE)


async def test_codex_recursion_guard_parses_mcp_list(monkeypatch) -> None:
    a = _adapter(CodexAdapter)
    servers = [
        {"name": "agent-bridge", "enabled": True, "transport": {"type": "stdio", "command": "uv", "args": ["run", "x"]}},
        {"name": "ab2", "enabled": True, "transport": {"type": "stdio", "command": "python", "args": ["-m", "agent_bridge.server"]}},
        {"name": "other", "enabled": True, "transport": {"type": "stdio", "command": "node", "args": []}},
        {"name": "agentbridge", "enabled": False, "transport": {}},
    ]

    async def fake_run_simple(exe, args, **kw):
        return 0, json.dumps(servers), ""

    monkeypatch.setattr("agent_bridge.adapters.codex.run_simple", fake_run_simple)
    args = await a._recursion_guard_args(EXE)
    assert args == ["-c", "mcp_servers.agent-bridge.enabled=false", "-c", "mcp_servers.ab2.enabled=false"]


def test_antigravity_docs_sample() -> None:
    a = _adapter(AntigravityAdapter)
    state, events = _feed(a, (FIX / "antigravity_docs_stream.jsonl").read_text(encoding="utf-8").splitlines())
    kinds = [e.event_type for e in events]
    assert "agent.message" in kinds and "agent.tool_call" in kinds and "agent.tool_result" in kinds
    msg = next(e for e in events if e.event_type == "agent.message")
    assert msg.payload["text"] == "Git rebase rewrites history.\n"
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "success"
    assert outcome.session_id == "c3b66b04-872b-4fbe-a3a4-058a026ef20a"
    assert outcome.usage["total_tokens"] == 11007


@pytest.mark.parametrize("status, expected", [("CANCELED", "cancelled"), ("INTERRUPTED", "interrupted"), ("WAITING", "error"), ("ERROR", "error")])
def test_antigravity_terminal_statuses(status: str, expected: str) -> None:
    a = _adapter(AntigravityAdapter)
    state, _ = _feed(a, [json.dumps({"event": "result", "result": {"conversation_id": "c1", "status": status, "response": "", "error": "boom" if status == "ERROR" else None}})])
    outcome = a.finalize(state, 1 if status == "ERROR" else 0)
    assert outcome.agent_status == expected
    if status == "WAITING":
        assert outcome.failure_kind == FailureKind.PERMISSION_DENIED


async def test_antigravity_command_uses_stream_json_stdin() -> None:
    a = _adapter(AntigravityAdapter)
    req = RunRequest(task_id="t", agent_id="x", prompt='say "hi" & /model', cwd=Path("D:/w"), permission_profile="workspace_write", resume_session_id="c3b66b04-872b-4fbe-a3a4-058a026ef20a")
    spec = await a.build_command(req, EXE)
    assert spec.args[:4] == ["--input-format", "stream-json", "--output-format", "stream-json"]
    assert ["--mode", "accept-edits"] == spec.args[spec.args.index("--mode"):spec.args.index("--mode") + 2]
    assert "--conversation" in spec.args and "-p" not in spec.args
    msg = json.loads(spec.stdin.decode())
    assert msg["event"] == "user" and msg["message"]["content"].startswith('say "hi" & /model')


def test_antigravity_real_quota_sample_is_classified() -> None:
    """REAL output captured from agy 1.5.22 on this machine (Google account quota exhausted)."""
    a = _adapter(AntigravityAdapter)
    state, events = _feed(a, (FIX / "antigravity_real_quota_exhausted.jsonl").read_text(encoding="utf-8").splitlines())
    for line in (FIX / "antigravity_real_quota_exhausted.stderr.txt").read_text(encoding="utf-8").splitlines():
        events += a.parse_stderr_line(line, state)
    assert state.session_id == "75a21494-2f8a-4100-b841-4098502618a0"
    assert "step:error_message" not in state.unknown_types
    outcome = a.finalize(state, 3)
    assert outcome.agent_status == "error" and outcome.failure_kind == FailureKind.QUOTA_EXCEEDED
    assert any(e.event_type == "agent.error" and "RESOURCE_EXHAUSTED" in e.payload["message"] for e in events)


def test_antigravity_real_success_sample() -> None:
    """REAL output captured from agy 1.5.22 (successful one-word answer)."""
    a = _adapter(AntigravityAdapter)
    state, events = _feed(a, (FIX / "antigravity_real_success.jsonl").read_text(encoding="utf-8").splitlines())
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "success" and outcome.summary.strip() == "AGENTBRIDGE_OK"
    assert outcome.session_id == "820b9328-7e46-4487-8334-654a50ce7f1e"
    assert [e.event_type for e in events].count("agent.message") == 1


def test_antigravity_real_denied_command_is_not_success() -> None:
    """REAL output: agy reported SUCCESS with an empty response after headless auto-denied a shell command."""
    a = _adapter(AntigravityAdapter)
    state, events = _feed(a, (FIX / "antigravity_real_denied_command.jsonl").read_text(encoding="utf-8").splitlines())
    for line in (FIX / "antigravity_real_denied_command.stderr.txt").read_text(encoding="utf-8").splitlines():
        events += a.parse_stderr_line(line, state)
    kinds = [e.event_type for e in events]
    assert "agent.permission_required" in kinds
    assert kinds.count("agent.tool_result") == 2  # read_file DONE + run_command ERROR
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "error" and outcome.failure_kind == FailureKind.PERMISSION_DENIED
    assert "Bash" in outcome.error_message


async def test_antigravity_prompt_note_about_shell() -> None:
    req = RunRequest(task_id="t", agent_id="x", prompt="# task", cwd=Path("D:/w"), permission_profile="workspace_write")
    msg = json.loads((await _adapter(AntigravityAdapter).build_command(req, EXE)).stdin.decode())
    assert "write_to_file" in msg["message"]["content"]
    # (a --settings FILE that cannot be read would be refused by the exec gate; inline settings are inspected)
    custom = _adapter(AntigravityAdapter, permission_args={"workspace_write": [
        "--mode", "accept-edits", "--settings", '{"permissions":{"allow":["read_file(*)"]}}']})
    msg = json.loads((await custom.build_command(req, EXE)).stdin.decode())
    assert msg["message"]["content"] == "# task"
    req.permission_profile = "restricted_exec"
    opted_in = _adapter(AntigravityAdapter, options={"allow_unsandboxed_exec": True})
    msg = json.loads((await opted_in.build_command(req, EXE)).stdin.decode())
    assert "only build/test commands are allowed" in msg["message"]["content"]


async def test_antigravity_restricted_exec_allow_list(monkeypatch) -> None:
    import re as _re

    monkeypatch.setattr(AntigravityAdapter, "os_sandbox_supported", staticmethod(lambda: False))
    with pytest.raises(BridgeError) as exc:
        _adapter(AntigravityAdapter).permission_args("restricted_exec")
    assert exc.value.code == "capability_not_supported" and "allow_unsandboxed_exec" in exc.value.message
    a = _adapter(AntigravityAdapter, options={"allow_unsandboxed_exec": True})
    req = RunRequest(task_id="t", agent_id="x", prompt="# t", cwd=Path("D:/w"), permission_profile="restricted_exec")
    args = (await a.build_command(req, EXE)).args
    assert args[args.index("--mode") + 1] == "accept-edits" and "--sandbox" in args
    assert "--dangerously-skip-permissions" not in args
    allow = json.loads(args[args.index("--settings") + 1])["permissions"]["allow"]
    regexes = [r[len("command(regex:"):-1] for r in allow if r.startswith("command(regex:")]
    assert len(regexes) * 2 == len(allow)  # every pattern also as unsandboxed(...)

    def allowed(line: str) -> bool:
        return any(_re.fullmatch(rx, line) for rx in regexes)

    for ok in ["python -B -m unittest discover -s tests -t .", "python -m pytest -q", "git status --short", "npm test", "dotnet test"]:
        assert allowed(ok), ok
    for bad in ["whoami", "python x.py; whoami", "python a.py | out-file x", "git push", "npm publish", "rm -rf /", "git status && curl x"]:
        assert not allowed(bad), bad
    with pytest.raises(BridgeError):
        _adapter(AntigravityAdapter, options={"exec_allow": [".*"], "allow_unsandboxed_exec": True}).permission_args("restricted_exec")


def test_kiro_real_not_logged_in_sample() -> None:
    """REAL output captured from kiro-cli 3.8.1 on this machine before login."""
    a = _adapter(KiroAdapter)
    state, events = _feed(a, (FIX / "kiro_real_not_logged_in.jsonl").read_text(encoding="utf-8").splitlines())
    outcome = a.finalize(state, 1)
    assert outcome.agent_status == "error" and outcome.failure_kind == FailureKind.AUTH_REQUIRED
    assert events[0].payload["stage"] == "auth"
    assert outcome.agent_reported == "runError:auth"


def test_kiro_real_success_sample() -> None:
    """REAL output from kiro-cli 3.8.1: one-word answer, no tools."""
    a = _adapter(KiroAdapter)
    state, events = _feed(a, (FIX / "kiro_real_success.jsonl").read_text(encoding="utf-8").splitlines())
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "success" and outcome.summary == "AGENTBRIDGE_OK"
    assert outcome.session_id == "sess_095daab2-16ef-4be0-b372-ea3cca3496a1"
    assert outcome.agent_reported == "runFinished:success:end_turn"
    assert not state.unknown_types, state.unknown_types
    assert any(e.event_type == "agent.usage" for e in events)


def test_kiro_partial_text_survives_a_truncated_stream() -> None:
    """A run killed mid-stream (timeout/cancel) has no runFinished, so final_text stays empty.
    The streamed chunks must still be reachable for the partial summary."""
    a = _adapter(KiroAdapter)
    lines = (FIX / "kiro_real_success.jsonl").read_text(encoding="utf-8").splitlines()
    state, _events = _feed(a, [line for line in lines if '"runFinished"' not in line])
    assert state.final_text is None
    assert a.partial_text(state) == "AGENTBRIDGE_OK"
    request = RunRequest(task_id="t", agent_id="x", prompt="p", cwd=Path("."), permission_profile="read_only")
    a.sync_progress(request, state)
    assert request.progress.summary == "AGENTBRIDGE_OK"
    assert request.progress.session_id == "sess_095daab2-16ef-4be0-b372-ea3cca3496a1"


def test_kiro_real_tool_calls_sample() -> None:
    """REAL output from kiro-cli 3.8.1: read_file then fs_write."""
    a = _adapter(KiroAdapter)
    state, events = _feed(a, (FIX / "kiro_real_tools.jsonl").read_text(encoding="utf-8").splitlines())
    calls = [e.payload["tool"] for e in events if e.event_type == "agent.tool_call"]
    results = [(e.payload["tool"], e.payload["status"]) for e in events if e.event_type == "agent.tool_result"]
    assert calls == ["Read File", "Write File"]
    assert results == [("Read File", "completed"), ("Write File", "completed")]
    assert "hello from file" in a.finalize(state, 0).summary


def test_kiro_real_policy_denial_sample() -> None:
    """REAL output from kiro-cli 3.8.1 with an AgentBridge-style profile: whoami denied by the profile,
    an outside-workspace write refused in headless mode."""
    a = _adapter(KiroAdapter)
    state, events = _feed(a, (FIX / "kiro_real_policy_denial.jsonl").read_text(encoding="utf-8").splitlines())
    for line in (FIX / "kiro_real_policy_denial.stderr.txt").read_text(encoding="utf-8").splitlines():
        events += a.parse_stderr_line(line, state)
    denials = [e.payload for e in events if e.event_type == "agent.permission_required"]
    assert any(d.get("capability") == "shell" and d.get("resource") == "whoami" for d in denials)
    assert any("outcome" in d for d in denials)  # the stderr [denied] line
    outcome = a.finalize(state, 0)
    assert outcome.agent_status == "success"  # the agent finished its turn and reported the refusals
    assert any("refused by the worker's permission policy" in w for w in outcome.warnings)


def test_kiro_generated_profiles(tmp_path: Path, monkeypatch) -> None:
    from agent_bridge.adapters.kiro import build_profile, remove_generated_profiles

    ro = build_profile("read_only", [], [])
    assert ro["tools"] == ["read"] and ro["includeMcpJson"] is False
    effects = {(r["capability"], r["effect"]) for r in ro["permissions"]["rules"]}
    assert {("fs_write", "deny"), ("shell", "deny"), ("mcp", "deny"), ("subagent", "deny")} <= effects
    ww = build_profile("workspace_write", [], [])
    assert {"capability": "fs_write", "match": ["./**"], "effect": "allow"} in ww["permissions"]["rules"]
    rx = build_profile("restricted_exec", ["python *"], ["C:/Tools/Python/**"])
    deny = next(r for r in rx["permissions"]["rules"] if r["capability"] == "shell" and r["effect"] == "deny")
    assert deny == {"capability": "shell", "match": ["*"], "exclude": ["python *"], "effect": "deny"}

    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kh"))
    a = _adapter(KiroAdapter, options={"exec_read_paths": ["C:\\Tools\\Python"]})
    path = a.ensure_profile("restricted_exec")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["name"] == "agentbridge-restricted-exec" and path.parent == tmp_path / "kh" / "agents"
    assert {"capability": "fs_read", "match": ["C:/Tools/Python/**"], "effect": "allow"} in data["permissions"]["rules"]
    mtime = path.stat().st_mtime_ns
    a.ensure_profile("restricted_exec")
    assert path.stat().st_mtime_ns == mtime  # unchanged content is not rewritten
    with pytest.raises(BridgeError):
        _adapter(KiroAdapter, options={"exec_commands": ["*"]}).ensure_profile("restricted_exec")
    assert remove_generated_profiles() == [str(path)]


async def test_kiro_command_building(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kh"))
    a = _adapter(KiroAdapter)
    ws = tmp_path / "ws"
    ws.mkdir()
    req = RunRequest(task_id="t", agent_id="x", prompt="p", cwd=ws, permission_profile="restricted_exec", resume_session_id="sess_1")
    spec = await a.build_command(req, EXE)
    assert spec.args[:5] == ["chat", "--v3", "--no-interactive", "--output-format", "stream-json"]
    assert spec.args[spec.args.index("--agent") + 1] == "agentbridge-restricted-exec"
    assert "--trust-tools=" in spec.args and "--sandbox" in spec.args
    assert "--trust-all-tools" not in spec.args
    assert spec.args[spec.args.index("--resume-id") + 1] == "sess_1"
    assert (tmp_path / "kh" / "agents" / "agentbridge-restricted-exec.json").is_file()
    req.permission_profile = "workspace_write"
    assert "--sandbox" not in (await a.build_command(req, EXE)).args
    # a repository must not be able to replace AgentBridge's profile
    (ws / ".kiro" / "agents").mkdir(parents=True)
    (ws / ".kiro" / "agents" / "agentbridge-workspace-write.json").write_text("{}", encoding="utf-8")
    with pytest.raises(BridgeError) as exc:
        await a.build_command(req, EXE)
    assert exc.value.code == "unsafe_workspace"


def test_fallback_executable_used_only_when_not_configured(tmp_path: Path, monkeypatch) -> None:
    exe = tmp_path / "Kiro-Cli" / "kiro-cli.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert _adapter(KiroAdapter).resolve().path == str(exe.resolve())
    assert _adapter(KiroAdapter, executable="kiro-cli").resolve() is not None
    assert _adapter(KiroAdapter, executable=str(tmp_path / "other.exe")).resolve() is None


def test_antigravity_stderr_permission_notice() -> None:
    a = _adapter(AntigravityAdapter)
    state = a.new_state()
    events = a.parse_stderr_line("run_command was soft-denied: permission required, add command(git) to permissions.allow", state)
    assert events and events[0].event_type == "agent.permission_required"


def test_codex_prefers_desktop_bundled_cli(tmp_path: Path, monkeypatch) -> None:
    bundled = tmp_path / "OpenAI" / "Codex" / "bin" / "abc123" / "codex.exe"
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"MZ")
    npm_dir = tmp_path / "npm"
    npm_dir.mkdir()
    (npm_dir / "codex.cmd").write_text("@echo off", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("PATH", str(npm_dir))
    assert _adapter(CodexAdapter).resolve().path == str(bundled.resolve())
    assert _adapter(CodexAdapter, executable="codex").resolve().path == str(bundled.resolve())
    assert _adapter(CodexAdapter, executable=str(npm_dir / "codex.cmd")).resolve().entry_type == "cmd"

def test_permission_overrides_and_custom_profile() -> None:
    a = _adapter(KiroAdapter, permission_args={"read_only": ["--trust-tools=read_file"], "custom": ["--trust-tools=read_file,grep_search"]})
    assert a.permission_args("read_only") == ["--trust-tools=read_file"]
    assert a.permission_args("custom") == ["--trust-tools=read_file,grep_search"]
    with pytest.raises(BridgeError):
        _adapter(CodexAdapter).permission_args("custom")


def test_error_classification() -> None:
    assert classify_error_text("Error: not logged in, run codex login") == FailureKind.AUTH_REQUIRED
    assert classify_error_text("HTTP 429 Too Many Requests") == FailureKind.QUOTA_EXCEEDED
    assert classify_error_text("[denied] tool permission approval is not supported") == FailureKind.PERMISSION_DENIED
    assert classify_error_text("segfault") == FailureKind.AGENT_ERROR


def test_registry_supports_new_adapter_without_core_changes() -> None:
    from fake_adapter import FakeAdapter

    register_adapter("fake-registered", FakeAdapter)
    assert load_adapter_class("fake-registered") is FakeAdapter
    assert load_adapter_class("fake_adapter:FakeAdapter") is FakeAdapter
    cfg = BridgeConfig(agents={
        "a": AgentConfig(adapter="fake-registered"),
        "b": AgentConfig(adapter="fake_adapter:FakeAdapter", enabled=False),
        "c": AgentConfig(adapter="does.not.exist:Nope"),
        "d": AgentConfig(adapter="unknown-name"),
    })
    reg = AgentRegistry(cfg)
    assert reg.adapter_for_dispatch("a").adapter_name == "fake"
    with pytest.raises(BridgeError) as e1:
        reg.adapter_for_dispatch("b")
    assert e1.value.code == "agent_disabled"
    for bad in ("c", "d"):
        with pytest.raises(BridgeError) as e2:
            reg.adapter_for_dispatch(bad)
        assert e2.value.code == "config_error"
    with pytest.raises(BridgeError) as e3:
        reg.get("zzz")
    assert e3.value.code == "unknown_agent"
