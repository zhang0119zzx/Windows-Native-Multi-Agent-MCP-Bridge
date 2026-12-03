"""MOCK end-to-end over the real MCP STDIO transport.

Starts ``python -m agent_bridge.server`` as a subprocess and talks to it with the official MCP
client, while the workers are the FAKE agent CLI. Verifies the tool surface, that worker
output never corrupts the MCP stream, error codes, and what happens when the client leaves.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from agent_bridge.models import TaskStatus as S
from agent_bridge.processes.windows import is_same_process_alive

from ..conftest import FAKES, fake_config, make_manager

EXPECTED_TOOLS = {
    "list_agents", "health_check", "dispatch_task", "dispatch_batch", "list_tasks", "get_task_status",
    "get_task_result", "get_task_logs", "wait_tasks", "cancel_task", "get_task_diff", "resume_task",
    "send_message", "retry_task", "cleanup_workspace",
    "report_task_acceptance", "report_workflow_result", "list_workflow_results", "get_productivity_summary",
}


def server_params(tmp_path: Path, supervisor: str = "sup") -> StdioServerParameters:
    cfg = tmp_path / "agents.toml"
    cfg.write_text(
        '[bridge]\nmax_concurrent_tasks = 3\n'
        '[agents.fake1]\nadapter = "fake_adapter:FakeAdapter"\n'
        '[agents.fake2]\nadapter = "fake_adapter:FakeAdapter"\n'
        '[agents.disabled]\nadapter = "fake_adapter:FakeAdapter"\nenabled = false\n',
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(FAKES)
    env.pop("AGENT_BRIDGE_PARENT_TASK_ID", None)
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "agent_bridge.server", "--supervisor", supervisor, "--config", str(cfg), "--data-dir", str(tmp_path / "data")],
        env=env,
        cwd=str(tmp_path),
    )


async def call(client: Client, name: str, args: dict) -> dict:
    result = await client.call_tool(name, args)
    assert not result.is_error, [c.text for c in result.content]
    return result.structured_content


async def call_error(client: Client, name: str, args: dict) -> str:
    result = await client.call_tool(name, args)
    assert result.is_error
    return result.content[0].text


async def test_full_tool_surface_over_stdio(tmp_path: Path, git_repo: Path) -> None:
    async with Client(server_params(tmp_path), read_timeout_seconds=60) as client:
        tool_defs = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tool_defs) == EXPECTED_TOOLS

        # Guard the critical guidance at the actual MCP boundary, not just in AGENTS.md.
        for name, phrases in {
            "dispatch_task": ("direct execution", "net benefit", "acceptance criteria"),
            "dispatch_batch": ("fewest workers", "critical path"),
            "wait_tasks": ("next useful work", "takeover"),
            "get_task_result": ("not acceptance", "unknown"),
            "resume_task": ("fixing it yourself", "targeted rework"),
            "retry_task": ("partial work", "automatic retry loop"),
        }.items():
            description = " ".join((tool_defs[name].description or "").lower().split())
            for phrase in phrases:
                assert phrase in description, (name, phrase)

        agents = await call(client, "list_agents", {})
        assert agents["supervisor"] == "sup"
        by_id = {a["agent"]: a for a in agents["agents"]}
        assert by_id["fake1"]["dispatchable"] and not by_id["disabled"]["dispatchable"]

        health = await call(client, "health_check", {"agent": "fake1"})
        assert health["bridge"]["job_objects"] is True and health["agents"][0]["status"] == "ok"

        # heavy worker output must not leak into the MCP stdout stream
        task = await call(client, "dispatch_task", {
            "agent": "fake1", "title": "write", "repository": str(git_repo), "permission_profile": "workspace_write",
            "prompt": "FAKE:spam=500\nFAKE:write=src/feature.py:print(1)", "allowed_paths": ["src"],
        })
        assert task["status"] == "queued"
        batch = await call(client, "dispatch_batch", {"tasks": [
            {"agent": "fake2", "title": "ro", "prompt": "FAKE:sleep=0.3", "repository": str(git_repo)},
            {"agent": "disabled", "title": "x", "prompt": "x", "repository": str(git_repo)},
        ]})
        assert batch["dispatched"] == 1 and batch["results"][1]["error"]["code"] == "agent_disabled"
        ids = [task["task_id"], batch["results"][0]["task_id"]]
        done = {"completed": False}
        for _ in range(20):
            done = await call(client, "wait_tasks", {"task_ids": ids, "timeout_seconds": 5})
            if done["completed"]:
                break
        assert done["completed"], done
        assert {t["status"] for t in done["tasks"]} == {"succeeded"}

        result = await call(client, "get_task_result", {"task_id": task["task_id"]})
        assert result["changed_files"] == ["src/feature.py"] and result["verification"]["allowed_paths_violations"] == []
        verdict = await call(client, "report_task_acceptance", {
            "task_id": task["task_id"], "status": "accepted", "evidence": "Verified expected file and content",
        })
        assert verdict["source"] == "supervisor_reported"
        reviewed = await call(client, "get_task_result", {"task_id": task["task_id"]})
        assert reviewed["status"] == "succeeded" and reviewed["outcome"]["acceptance"]["status"] == "accepted"
        diff = await call(client, "get_task_diff", {"task_id": task["task_id"], "mode": "full"})
        assert "+print(1)" in diff["diff"]
        logs = await call(client, "get_task_logs", {"task_id": task["task_id"], "limit": 10})
        assert len(logs["items"]) == 10 and logs["next_offset"] == 10 and logs["total"] > 500
        status = await call(client, "get_task_status", {"task_id": task["task_id"]})
        assert status["status"] == "succeeded" and status["owned_by_this_bridge"]
        listing = await call(client, "list_tasks", {"agent": "fake1"})
        assert listing["total"] == 1

        resumed = await call(client, "resume_task", {"task_id": task["task_id"], "prompt": "FAKE:write=src/more.py:2"})
        await call(client, "wait_tasks", {"task_ids": [resumed["task_id"]], "timeout_seconds": 20})
        retried = await call(client, "retry_task", {"task_id": batch["results"][0]["task_id"]})
        assert retried["kind"] == "retry"

        long = await call(client, "dispatch_task", {"agent": "fake2", "title": "long", "prompt": "FAKE:sleep=60", "repository": str(git_repo)})
        await asyncio.sleep(1.5)
        cancelled = await call(client, "cancel_task", {"task_id": long["task_id"]})
        assert cancelled["status"] == "cancelled"
        msg = await call_error(client, "send_message", {"task_id": "task_nope", "message": "x"})
        assert "[unknown_task]" in msg

        err = await call_error(client, "cleanup_workspace", {"task_id": task["task_id"]})
        assert "[workspace_dirty]" in err
        cleaned = await call(client, "cleanup_workspace", {"task_id": task["task_id"], "force": True, "delete_branch": True})
        assert cleaned["actions"]

        assert "[unknown_agent]" in await call_error(client, "dispatch_task", {"agent": "ghost", "title": "t", "prompt": "p", "repository": str(git_repo)})
        assert "[invalid_argument]" in await call_error(client, "list_tasks", {"status": "bogus"})
        await call(client, "wait_tasks", {"task_ids": [retried["task_id"]], "timeout_seconds": 20})
        all_ids = ids + [resumed["task_id"], retried["task_id"], long["task_id"]]
        report = {"workflow_id": "stdio-sample", "repository": str(git_repo), "task_type": "feature",
                  "mode": "mixed", "result": "accepted", "task_ids": all_ids}
        saved = await call(client, "report_workflow_result", {"report": report})
        assert saved == await call(client, "report_workflow_result", {"report": report})
        page = await call(client, "list_workflow_results", {"repository": str(git_repo)})
        assert page["total"] == 1 and page["workflows"][0]["elapsed_seconds"] is None
        attempts = {a["task_id"]: a for a in page["workflows"][0]["attempts"]}
        assert len(attempts) == 5
        assert attempts[long["task_id"]]["status"] == "cancelled"
        assert attempts[task["task_id"]]["acceptance"]["status"] == "accepted"
        assert attempts[resumed["task_id"]]["parent_task_id"] == task["task_id"]
        assert attempts[retried["task_id"]]["parent_task_id"] == ids[1]
        assert attempts[task["task_id"]]["dispatch_supervisor"] == "sup"
        assert "[report_conflict]" in await call_error(client, "report_workflow_result", {
            "report": {**report, "workflow_id": "duplicate-attempts"},
        })
        assert "[invalid_argument]" in await call_error(client, "report_workflow_result", {
            "report": {**report, "workflow_id": "missing-parent", "task_ids": [resumed["task_id"]]},
        })
        solo = {**report, "workflow_id": "solo-baseline", "mode": "solo", "task_ids": [],
                "elapsed_seconds": 42, "first_pass_accepted": True}
        await call(client, "report_workflow_result", {"report": solo})
        assert (await call(client, "list_workflow_results", {"repository": str(git_repo)}))["total"] == 2
        history = await call(client, "get_productivity_summary", {"repository": str(git_repo), "task_type": "feature"})
        assert history["policy"]["mode"] == "adaptive"
        assert history["matched_reports"] == 2 and history["sampled_reports"] == 2
        assert sum(g["samples"] for g in history["workflow_groups"]) == 2
        assert sum(g["attempts"] for g in history["worker_groups"]) == 5
        assert sum(g["reviewed"] for g in history["worker_groups"]) == 1


async def test_supervisor_cannot_dispatch_to_itself_over_stdio(tmp_path: Path, git_repo: Path) -> None:
    async with Client(server_params(tmp_path, supervisor="fake1"), read_timeout_seconds=60) as client:
        text = await call_error(client, "dispatch_task", {"agent": "fake1", "title": "t", "prompt": "p", "repository": str(git_repo)})
        assert "[self_dispatch_forbidden]" in text
        agents = await call(client, "list_agents", {})
        assert {a["agent"]: a for a in agents["agents"]}["fake1"]["is_supervisor"] is True


async def test_client_exit_leaves_no_orphans_or_unknown_states(tmp_path: Path, git_repo: Path) -> None:
    async with Client(server_params(tmp_path), read_timeout_seconds=60) as client:
        task = await call(client, "dispatch_task", {
            "agent": "fake1", "title": "long", "prompt": "FAKE:spawn_child\nFAKE:sleep=120", "repository": str(git_repo),
        })
        for _ in range(50):
            status = await call(client, "get_task_status", {"task_id": task["task_id"]})
            if status["status"] == "running" and status["event_count"] >= 3:
                break
            await asyncio.sleep(0.2)
        events = await call(client, "get_task_logs", {"task_id": task["task_id"], "event_types": ["agent.tool_call"]})
        child_pid = events["items"][0]["payload"]["pid"]
        worker_pid = status["pid"]
    # client gone -> server exits; whether it shut down cleanly or was killed, workers must be dead
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and (is_same_process_alive(child_pid, None) or is_same_process_alive(worker_pid, None)):
        await asyncio.sleep(0.2)
    assert not is_same_process_alive(child_pid, None)
    assert not is_same_process_alive(worker_pid, None)
    # and after a restart no task is left in a non-terminal state
    cfg = fake_config(tmp_path)
    mgr = make_manager(cfg)
    await mgr.start()
    try:
        record = mgr.storage.get_task(task["task_id"])
        assert record.status == S.INTERRUPTED
    finally:
        await mgr.shutdown()
        mgr.storage.close()
