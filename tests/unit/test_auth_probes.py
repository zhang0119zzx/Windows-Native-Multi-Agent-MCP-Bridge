"""Login probes of the Antigravity and CodeBuddy adapters.

Sample provenance:
* antigravity_real_usage.json - REAL `agy usage --json` output of agy 1.5.22 on this machine (logged in).
* codebuddy_real_not_logged_in.jsonl - REAL output of codebuddy 2.188.1 before login.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_bridge.adapters import antigravity as agy_mod
from agent_bridge.adapters import codebuddy as cb_mod
from agent_bridge.adapters.antigravity import AntigravityAdapter, usage_summary
from agent_bridge.adapters.codebuddy import PROBE_ARGS, CodeBuddyAdapter
from agent_bridge.config import AgentConfig, BridgeConfig
from agent_bridge.processes.windows import ResolvedExecutable, validate_cmd_args

FIX = Path(__file__).parents[1] / "fixtures"
EXE = ResolvedExecutable("C:/fake/cli.cmd", "cmd")


class FakeRun:
    def __init__(self, code, out="", err=""):
        self.result = (code, out, err)
        self.calls = []

    async def __call__(self, exe, args, **kwargs):
        self.calls.append((args, kwargs))
        return self.result


# ---------------------------------------------------------------- Antigravity
def test_usage_summary_real_sample() -> None:
    data = json.loads((FIX / "antigravity_real_usage.json").read_text(encoding="utf-8"))
    text = usage_summary(data)
    assert text.startswith("quota remaining: ")
    assert "Gemini Models: week 26%, 5h 98%" in text
    assert "EXHAUSTED" not in text


def test_usage_summary_exhausted() -> None:
    data = {"command": {"data": {"groups": [{"name": "G", "buckets": [{"window": "5h", "remaining_fraction": 0}]}]}}}
    assert usage_summary(data).startswith("QUOTA EXHAUSTED")


async def test_antigravity_auth_logged_in(monkeypatch) -> None:
    run = FakeRun(0, (FIX / "antigravity_real_usage.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(agy_mod, "run_simple", run)
    a = AntigravityAdapter("antigravity", AgentConfig(), BridgeConfig())
    authed, detail = await a.auth_status(EXE, 20)
    assert authed is True and "quota remaining" in detail
    assert run.calls[0][0] == ["usage", "--json"]


@pytest.mark.parametrize("result, expected", [
    ((1, "", "Error: not logged in. Please sign in"), False),
    ((1, "", "network unreachable"), None),
    ((None, "", ""), None),
])
async def test_antigravity_auth_failures(monkeypatch, result, expected) -> None:
    monkeypatch.setattr(agy_mod, "run_simple", FakeRun(*result))
    authed, _ = await AntigravityAdapter("antigravity", AgentConfig(), BridgeConfig()).auth_status(EXE, 20)
    assert authed is expected


def test_antigravity_quota_real_sample() -> None:
    from agent_bridge.adapters.antigravity import antigravity_quota

    q = antigravity_quota(json.loads((FIX / "antigravity_real_usage.json").read_text(encoding="utf-8")))
    assert q.supported and q.exhausted is False and len(q.windows) == 4
    gemini_week = next(w for w in q.windows if w.label == "Gemini Models · 每周")
    assert gemini_week.remaining_percent == 26.0 and gemini_week.resets_at.startswith("2026-12-08")
    # "1970-01-01" means no reset scheduled
    assert next(w for w in q.windows if w.label == "Claude and GPT models · 5 小时").resets_at is None


def test_antigravity_quota_exhausted_only_when_every_group_is_empty() -> None:
    from agent_bridge.adapters.antigravity import antigravity_quota

    def data(a, b):
        return {"command": {"data": {"groups": [
            {"name": "A", "buckets": [{"window": "5h", "remaining_fraction": a}]},
            {"name": "B", "buckets": [{"window": "5h", "remaining_fraction": b}]}]}}}

    assert antigravity_quota(data(0, 0.5)).exhausted is False
    assert antigravity_quota(data(0, 0)).exhausted is True


# ---------------------------------------------------------------- Codex / Kiro quota
def test_codex_quota_real_sample() -> None:
    """REAL account/rateLimits/read result (sanitized: rate-limit fields only) from codex-cli 0.173."""
    from agent_bridge.adapters.codex import codex_quota

    q = codex_quota(json.loads((FIX / "codex_real_rate_limits.json").read_text(encoding="utf-8")))
    assert q.exhausted is True
    assert [(w.label, w.remaining_percent) for w in q.windows] == [("5 小时窗口", 0.0), ("每周", 41.0)]
    assert q.windows[0].resets_at.endswith("+00:00")
    assert "plus" in q.note and "1 次免费额度重置" in q.note


def test_kiro_quota_real_sample() -> None:
    """REAL /usage result (sanitized) from kiro-cli 3.8.1 via ACP _kiro.dev/commands/execute."""
    from agent_bridge.adapters.kiro import kiro_quota

    q = kiro_quota(json.loads((FIX / "kiro_real_usage.json").read_text(encoding="utf-8")))
    plan, trial = q.windows
    assert plan.label == "Credits（套餐）" and plan.remaining_percent == 0.0 and plan.resets_at == "2027-01-01"
    assert trial.label == "Trial credits" and 0 < trial.remaining_percent < 100 and "天后过期" in trial.remaining
    assert q.exhausted is False  # trial credits are left
    assert q.note == "KIRO PRO"


def test_kiro_quota_failure_message() -> None:
    from agent_bridge.adapters.kiro import kiro_quota

    q = kiro_quota({"success": False, "message": "usage unavailable"})
    assert q.supported and not q.windows and "usage unavailable" in q.note


async def test_quota_failure_never_breaks_health(monkeypatch) -> None:
    from agent_bridge.adapters.codex import CodexAdapter
    from agent_bridge.errors import BridgeError

    a = CodexAdapter("codex", AgentConfig(), BridgeConfig())
    monkeypatch.setattr(a, "resolve", lambda: EXE)

    async def fake_run(exe, args, **kw):
        return (0, "codex-cli 9.9" if args == ["--version"] else "Logged in", "")

    async def boom(exe, timeout):
        raise BridgeError("timeout", "no response to account/rateLimits/read within 60s")

    import agent_bridge.adapters.base as base_mod
    import agent_bridge.adapters.codex as codex_mod
    monkeypatch.setattr(base_mod, "run_simple", fake_run)
    monkeypatch.setattr(codex_mod, "run_simple", fake_run)
    monkeypatch.setattr(a, "quota_status", boom)
    h = await a.check_availability()
    assert h.status == "ok" and h.available and h.quota.supported and "quota query failed" in h.quota.note


async def test_jsonrpc_client_roundtrip(tmp_path: Path) -> None:
    """JsonRpcClient against a tiny JSON-RPC server process (Python), including an error response."""
    import sys

    from agent_bridge.errors import BridgeError
    from agent_bridge.processes.jsonrpc import JsonRpcClient

    server = tmp_path / "srv.py"
    server.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if 'id' not in m: continue\n"
        "    if m['method'] == 'fail':\n"
        "        print(json.dumps({'id': m['id'], 'error': {'message': 'nope'}}), flush=True)\n"
        "    else:\n"
        "        print('noise line', flush=True)\n"
        "        print(json.dumps({'id': m['id'], 'result': {'echo': m['method']}}), flush=True)\n",
        encoding="utf-8",
    )
    exe = ResolvedExecutable(sys.executable, "exe")
    async with JsonRpcClient(exe, [str(server)], cwd=tmp_path) as rpc:
        await rpc.notify("hello")
        assert await rpc.request("ping", {}, timeout=10) == {"echo": "ping"}
        with pytest.raises(BridgeError) as exc:
            await rpc.request("fail", {}, timeout=10)
        assert "nope" in exc.value.message


async def test_codebuddy_quota_not_supported(tmp_path: Path) -> None:
    q = await _cb(tmp_path).quota_status(EXE, 20)
    assert q.supported is False and "没有查询剩余额度" in q.note


# ---------------------------------------------------------------- CodeBuddy
def _cb(tmp_path: Path, **options) -> CodeBuddyAdapter:
    return CodeBuddyAdapter("codebuddy", AgentConfig(options=options), BridgeConfig(data_dir=str(tmp_path)))


def _success_output() -> str:
    return "\n".join(json.dumps(o) for o in (
        {"type": "system", "subtype": "init", "session_id": "s", "permissionMode": "default", "mcp_servers": []},
        {"type": "assistant", "session_id": "s", "message": {"content": [{"type": "text", "text": "OK"}]}},
        {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "result": "OK",
         "usage": {"input_tokens": 3064, "output_tokens": 3}, "permission_denials": []},
    ))


def test_probe_args_are_safe() -> None:
    validate_cmd_args(PROBE_ARGS)  # passes through the codebuddy.cmd shim
    lowered = [a.lower() for a in PROBE_ARGS]
    assert "-y" not in lowered and not any("dangerously" in a or "bypass" in a for a in lowered)
    assert "--strict-mcp-config" in PROBE_ARGS and PROBE_ARGS[PROBE_ARGS.index("--max-turns") + 1] == "1"
    assert PROBE_ARGS[PROBE_ARGS.index("--tools") + 1] == "Read"


async def test_codebuddy_probe_success_is_cached(tmp_path: Path, monkeypatch) -> None:
    run = FakeRun(0, _success_output())
    monkeypatch.setattr(cb_mod, "run_simple", run)
    a = _cb(tmp_path)
    authed, detail = await a.auth_status(EXE, 20)
    assert authed is True and "3064 input tokens" in detail
    assert run.calls[0][1]["cwd"] == tmp_path / "codebuddy" / "probe"
    assert run.calls[0][1]["timeout"] >= 60
    authed, detail = await a.auth_status(EXE, 20)
    assert authed is True and "cached" in detail and len(run.calls) == 1
    # another executable is not served from the cache
    await a.auth_status(ResolvedExecutable("C:/other/codebuddy.cmd", "cmd"), 20)
    assert len(run.calls) == 2


async def test_codebuddy_probe_ttl_zero_always_probes(tmp_path: Path, monkeypatch) -> None:
    run = FakeRun(0, _success_output())
    monkeypatch.setattr(cb_mod, "run_simple", run)
    a = _cb(tmp_path, auth_probe_ttl_seconds=0)
    await a.auth_status(EXE, 20)
    await a.auth_status(EXE, 20)
    assert len(run.calls) == 2


async def test_codebuddy_probe_real_not_logged_in(tmp_path: Path, monkeypatch) -> None:
    run = FakeRun(0, (FIX / "codebuddy_real_not_logged_in.jsonl").read_text(encoding="utf-8"))
    monkeypatch.setattr(cb_mod, "run_simple", run)
    a = _cb(tmp_path)
    authed, detail = await a.auth_status(EXE, 20)
    assert authed is False and "Authentication required" in detail
    await a.auth_status(EXE, 20)
    assert len(run.calls) == 2  # failures are not cached


async def test_codebuddy_probe_disabled_and_timeout(tmp_path: Path, monkeypatch) -> None:
    run = FakeRun(None)
    monkeypatch.setattr(cb_mod, "run_simple", run)
    assert (await _cb(tmp_path, auth_probe=False).auth_status(EXE, 20))[0] is None
    assert not run.calls
    authed, detail = await _cb(tmp_path).auth_status(EXE, 20)
    assert authed is None and "timed out" in detail


async def test_codebuddy_probe_quota(tmp_path: Path, monkeypatch) -> None:
    out = json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": "s",
                      "errors": ["Insufficient credits: quota exceeded"], "permission_denials": []})
    monkeypatch.setattr(cb_mod, "run_simple", FakeRun(0, out))
    authed, detail = await _cb(tmp_path).auth_status(EXE, 20)
    assert authed is True and "QUOTA" in detail
