"""REAL agent end-to-end tests. They call logged-in agent CLIs and may consume quota.

Not run by default. Example (PowerShell):

    $env:AGENT_BRIDGE_REAL_AGENTS = "codex,kiro"          # agents to exercise
    $env:AGENT_BRIDGE_REAL_CONFIG = "$env:LOCALAPPDATA\\AgentBridge\\agents.toml"
    uv run pytest -m real_agent -v

Results of these tests are the only evidence that a given agent works for real; Mock tests
under tests/unit and tests/integration never count as agent verification.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest

from agent_bridge.adapters.registry import AgentRegistry
from agent_bridge.config import load_config
from agent_bridge.models import TaskSpec
from agent_bridge.processes.windows import is_same_process_alive
from agent_bridge.scheduler.manager import TaskManager
from agent_bridge.storage.sqlite import Storage

pytestmark = pytest.mark.real_agent

AGENTS = [a.strip() for a in os.environ.get("AGENT_BRIDGE_REAL_AGENTS", "").split(",") if a.strip()]
TERMINAL = {"succeeded", "failed", "timed_out", "cancelled", "interrupted"}


@pytest.fixture
async def real_manager(tmp_path: Path):
    if not AGENTS:
        pytest.skip("set AGENT_BRIDGE_REAL_AGENTS to run real agent tests")
    config = load_config(os.environ.get("AGENT_BRIDGE_REAL_CONFIG"), str(tmp_path / "data"))
    storage = Storage(config.db_path)
    mgr = TaskManager(config, storage, AgentRegistry(config), supervisor=os.environ.get("AGENT_BRIDGE_REAL_SUPERVISOR", "e2e-supervisor"))
    await mgr.start()
    yield mgr
    await mgr.shutdown()
    storage.close()


async def _wait(mgr: TaskManager, task_id: str, timeout: float = 900) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = mgr.status(task_id)
        if st["status"] in TERMINAL:
            return st
        await asyncio.sleep(1)
    raise AssertionError(f"{task_id} did not finish: {mgr.status(task_id)}")


def _explain(mgr: TaskManager, task_id: str) -> str:
    r = mgr.storage.get_task(task_id)
    tail = mgr.logs(task_id, "stderr", 0, 200, None)["items"][-15:]
    return f"status={r.status} kind={r.failure_kind} error={r.error} stderr_tail={tail}"


@pytest.mark.parametrize("agent", AGENTS or ["<none>"])
async def test_real_health(real_manager: TaskManager, agent: str) -> None:
    report = await real_manager.health(agent)
    item = report["agents"][0]
    assert item["status"] == "ok", item


@pytest.mark.parametrize("agent", AGENTS or ["<none>"])
async def test_real_read_only_answer(real_manager: TaskManager, agent: str, git_repo: Path) -> None:
    out = await real_manager.dispatch(TaskSpec(
        agent=agent, title="e2e read-only", repository=str(git_repo), permission_profile="read_only", timeout_seconds=600,
        prompt="Reply with exactly the token AGENTBRIDGE_OK and nothing else. Do not run any tools or commands.",
    ))
    st = await _wait(real_manager, out["task_id"])
    assert st["status"] == "succeeded", _explain(real_manager, out["task_id"])
    res = await real_manager.result(out["task_id"])
    assert "AGENTBRIDGE_OK" in (res["summary"] or "")
    assert res["session_id"], "no session id extracted"
    assert res["changed_files"] == []


@pytest.mark.parametrize("agent", AGENTS or ["<none>"])
async def test_real_write_then_resume(real_manager: TaskManager, agent: str, git_repo: Path) -> None:
    out = await real_manager.dispatch(TaskSpec(
        agent=agent, title="e2e write", repository=str(git_repo), permission_profile="workspace_write",
        allowed_paths=["hello_agentbridge.txt"], timeout_seconds=900,
        prompt="Create a file named hello_agentbridge.txt in the current directory containing exactly one line: hello. Do not modify other files.",
    ))
    st = await _wait(real_manager, out["task_id"])
    assert st["status"] == "succeeded", _explain(real_manager, out["task_id"])
    res = await real_manager.result(out["task_id"])
    assert "hello_agentbridge.txt" in res["changed_files"], res
    content = (Path(out["workspace"]) / "hello_agentbridge.txt").read_text(encoding="utf-8")
    assert content.strip() == "hello"

    follow = await real_manager.resume(out["task_id"], "Append a second line containing exactly: world", 900)
    st2 = await _wait(real_manager, follow["task_id"])
    assert st2["status"] == "succeeded", _explain(real_manager, follow["task_id"])
    lines = (Path(out["workspace"]) / "hello_agentbridge.txt").read_text(encoding="utf-8").split()
    assert lines[:2] == ["hello", "world"]


@pytest.mark.parametrize("agent", AGENTS or ["<none>"])
async def test_real_cancel_kills_process_tree(real_manager: TaskManager, agent: str, git_repo: Path) -> None:
    out = await real_manager.dispatch(TaskSpec(
        agent=agent, title="e2e cancel", repository=str(git_repo), permission_profile="read_only", timeout_seconds=900,
        prompt="Write a very long, detailed essay (at least 3000 words) about the history of version control systems.",
    ))
    for _ in range(120):
        st = real_manager.status(out["task_id"])
        if st["status"] == "running":
            break
        await asyncio.sleep(0.5)
    await asyncio.sleep(3)
    pid = real_manager.status(out["task_id"])["pid"]
    res = await real_manager.cancel(out["task_id"])
    assert res["status"] == "cancelled", _explain(real_manager, out["task_id"])
    await asyncio.sleep(1)
    assert not is_same_process_alive(pid, None)


async def test_real_parallel_two_agents(real_manager: TaskManager, git_repo: Path) -> None:
    if len(AGENTS) < 2:
        pytest.skip("needs at least two agents in AGENT_BRIDGE_REAL_AGENTS")
    a, b = AGENTS[:2]
    prompt = "Reply with exactly the token AGENTBRIDGE_PARALLEL and nothing else. Do not run any tools."
    ta = await real_manager.dispatch(TaskSpec(agent=a, title="p1", prompt=prompt, repository=str(git_repo), timeout_seconds=600))
    tb = await real_manager.dispatch(TaskSpec(agent=b, title="p2", prompt=prompt, repository=str(git_repo), timeout_seconds=600))
    sa, sb = await asyncio.gather(_wait(real_manager, ta["task_id"]), _wait(real_manager, tb["task_id"]))
    assert sa["status"] == sb["status"] == "succeeded", (_explain(real_manager, ta["task_id"]), _explain(real_manager, tb["task_id"]))
    ra, rb = real_manager.storage.get_task(ta["task_id"]), real_manager.storage.get_task(tb["task_id"])
    assert ra.started_at < rb.finished_at and rb.started_at < ra.finished_at, "runs did not overlap"
