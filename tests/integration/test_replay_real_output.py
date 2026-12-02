"""Regression tests: the REAL adapters + the REAL scheduler, fed with output RECORDED from the
real CLIs on this machine (tests/fixtures/*_real_*). The CLI process itself is a replay shim,
so these are Mock tests: they prove the bridge's interpretation of real output, not that the
agents work today (that is tests/e2e).

Main purpose: keep the three outcome levels separate and never report Antigravity's
"SUCCESS without doing anything" as a successful task again.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

from agent_bridge.config import AgentConfig
from agent_bridge.models import TaskSpec

from ..conftest import FAKES, fake_config, make_manager

FIX = Path(__file__).parents[1] / "fixtures"
TERMINAL = {"succeeded", "failed", "timed_out", "cancelled", "interrupted"}


def replay_shim(tmp_path: Path, name: str, stdout: str, stderr: str | None, code: int) -> Path:
    shim = tmp_path / f"{name}.cmd"
    err = str(FIX / stderr) if stderr else "-"
    shim.write_text(
        f'@"{sys.executable}" -X utf8 "{FAKES / "replay_cli.py"}" "{FIX / stdout}" "{err}" {code} %*\r\n',
        encoding="utf-8",
    )
    return shim


async def run_one(tmp_path: Path, git_repo: Path, adapter: str, shim: Path, profile: str, monkeypatch) -> tuple[dict, dict]:
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    cfg = fake_config(tmp_path, replay=AgentConfig(adapter=adapter, executable=str(shim)))
    mgr = make_manager(cfg)
    await mgr.start()
    try:
        out = await mgr.dispatch(TaskSpec(agent="replay", title="replay", prompt="# replay", repository=str(git_repo),
                                          permission_profile=profile))
        deadline = time.monotonic() + 30
        while mgr.status(out["task_id"])["status"] not in TERMINAL and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        return mgr.status(out["task_id"]), await mgr.result(out["task_id"])
    finally:
        await mgr.shutdown()
        mgr.storage.close()


async def test_antigravity_false_success_is_failed_with_three_levels(tmp_path, git_repo, monkeypatch) -> None:
    shim = replay_shim(tmp_path, "agy", "antigravity_real_denied_command.jsonl", "antigravity_real_denied_command.stderr.txt", 0)
    status, result = await run_one(tmp_path, git_repo, "antigravity", shim, "workspace_write", monkeypatch)
    assert status["status"] == "failed", result
    levels = result["outcome"]
    assert levels["process"] == {"exit_code": 0, "ok": True}            # 1. the process was fine
    assert levels["agent"]["reported"] == "result:SUCCESS"              # 2. the CLI claimed success ...
    assert levels["agent"]["conclusion"] == "error" and not levels["agent"]["ok"]   # ... the adapter disagrees
    assert levels["bridge_checks"]["write_task_without_changes"] is True
    assert levels["bridge_checks"]["permission_denials"] >= 1
    assert levels["acceptance"]["status"] == "not_applicable"           # 3. nothing to accept
    assert result["error"]["kind"] == "permission_denied"
    assert any("without any file changes" in w for w in result["warnings"])


async def test_antigravity_real_success_replay(tmp_path, git_repo, monkeypatch) -> None:
    shim = replay_shim(tmp_path, "agy", "antigravity_real_success.jsonl", None, 0)
    status, result = await run_one(tmp_path, git_repo, "antigravity", shim, "read_only", monkeypatch)
    assert status["status"] == "succeeded"
    assert result["outcome"]["agent"] == {"reported": "result:SUCCESS", "conclusion": "success", "ok": True}
    assert result["outcome"]["acceptance"]["status"] == "pending_supervisor_review"
    assert result["summary"].strip() == "AGENTBRIDGE_OK"


async def test_kiro_real_success_replay_and_generated_profile(tmp_path, git_repo, monkeypatch) -> None:
    shim = replay_shim(tmp_path, "kiro-cli", "kiro_real_success.jsonl", None, 0)
    argv_file = tmp_path / "argv.json"
    monkeypatch.setenv("REPLAY_ARGV_FILE", str(argv_file))
    status, result = await run_one(tmp_path, git_repo, "kiro", shim, "read_only", monkeypatch)
    assert status["status"] == "succeeded"
    assert result["session_id"] == "sess_095daab2-16ef-4be0-b372-ea3cca3496a1"
    assert result["outcome"]["agent"]["reported"] == "runFinished:success:end_turn"
    import json

    argv = json.loads(argv_file.read_text(encoding="utf-8"))
    assert argv[argv.index("--agent") + 1] == "agentbridge-read-only"
    assert (tmp_path / "kiro-home" / "agents" / "agentbridge-read-only.json").is_file()


async def test_process_failure_beats_agent_claim(tmp_path, git_repo, monkeypatch) -> None:
    """The CLI printed a successful result but exited non-zero: the task is not succeeded."""
    shim = replay_shim(tmp_path, "agy", "antigravity_real_success.jsonl", None, 5)
    status, result = await run_one(tmp_path, git_repo, "antigravity", shim, "read_only", monkeypatch)
    assert status["status"] == "failed"
    assert result["outcome"]["process"] == {"exit_code": 5, "ok": False}
    assert result["outcome"]["agent"]["reported"] == "result:SUCCESS"


async def test_kiro_auth_error_replay(tmp_path, git_repo, monkeypatch) -> None:
    shim = replay_shim(tmp_path, "kiro-cli", "kiro_real_not_logged_in.jsonl", None, 1)
    status, result = await run_one(tmp_path, git_repo, "kiro", shim, "read_only", monkeypatch)
    assert status["status"] == "failed" and result["error"]["kind"] == "auth_required"
