"""MOCK integration tests: every entry point that runs an agent again (retry_task, resume_task,
send_message on a finished task, dispatch_batch) re-checks permissions against the configuration
of the CURRENT bridge instance, not against what was allowed when the original task ran."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_bridge.adapters.antigravity import AntigravityAdapter
from agent_bridge.config import AgentConfig, ProjectConfig
from agent_bridge.errors import BridgeError
from agent_bridge.models import TaskRecord, TaskSpec, TaskStatus, iso, utcnow

from ..conftest import fake_config, make_manager
from .test_scheduler import wait_for


def _project_manager(tmp_path: Path, repo: Path, workers: list[str], **agents: AgentConfig):
    config = fake_config(tmp_path, **agents)
    config.projects = {"demo": ProjectConfig(path=str(repo), supervisor="sup", workers=workers)}
    mgr = make_manager(config)
    mgr.project_id, mgr.project = "demo", config.projects["demo"]
    return mgr


async def _finished_task(tmp_path: Path, repo: Path) -> str:
    """Run one task while fake1 IS a worker of the project (first bridge instance)."""
    first = _project_manager(tmp_path, repo, ["fake1", "fake2"])
    await first.start()
    try:
        out = await first.dispatch(TaskSpec(agent="fake1", title="t", prompt="FAKE:write=a.txt:x", repository=str(repo),
                                            permission_profile="workspace_write"))
        st = await wait_for(first, out["task_id"])
        assert st["status"] == "succeeded"
    finally:
        await first.shutdown()
        first.storage.close()
    return out["task_id"]


async def test_worker_removed_from_project_cannot_be_reached_again(tmp_path: Path, git_repo: Path) -> None:
    task_id = await _finished_task(tmp_path, git_repo)
    # The user removes fake1 from the project's workers; a restarted MCP server loads that config.
    second = _project_manager(tmp_path, git_repo, ["fake2"])
    await second.start()
    try:
        for call in (lambda: second.retry(task_id), lambda: second.resume(task_id, "more", None),
                     lambda: second.send_message(task_id, "more")):
            with pytest.raises(BridgeError) as err:
                await call()
            assert err.value.code == "worker_not_allowed"
        batch = await second.dispatch_batch([TaskSpec(agent="fake1", title="t", prompt="p", repository=str(git_repo))])
        assert batch["results"][0]["error"]["code"] == "worker_not_allowed"
        assert second.storage.list_tasks(limit=10)[1] == 1  # nothing new was queued
    finally:
        await second.shutdown()
        second.storage.close()


async def test_disabled_agent_cannot_be_retried_or_resumed(tmp_path: Path, git_repo: Path) -> None:
    task_id = await _finished_task(tmp_path, git_repo)
    second = _project_manager(tmp_path, git_repo, ["fake1"], fake1=AgentConfig(adapter="fake_adapter:FakeAdapter", enabled=False))
    for call in (lambda: second.retry(task_id), lambda: second.resume(task_id, "more", None)):
        with pytest.raises(BridgeError) as err:
            await call()
        assert err.value.code == "agent_disabled"
    second.storage.close()


async def test_antigravity_opt_out_blocks_retry_and_resume_of_restricted_exec(tmp_path: Path, git_repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(AntigravityAdapter, "os_sandbox_supported", staticmethod(lambda: False))
    config = fake_config(tmp_path, agy=AgentConfig(adapter="antigravity", executable="C:/none/agy.exe",
                                                    options={"allow_unsandboxed_exec": False}))
    mgr = make_manager(config)
    now = iso(utcnow()) or ""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    # A restricted_exec task that ran earlier while the opt-in was on.
    mgr.storage.insert_task(TaskRecord(
        task_id="task_20260101000000_0000abcd", agent="agy", title="t", prompt="p", status=TaskStatus.SUCCEEDED,
        permission_profile="restricted_exec", workspace_mode="worktree", repository=str(git_repo), base_ref="HEAD",
        base_commit="0" * 40, workspace=str(workspace), workspace_created=True, timeout_seconds=60, session_id="sess-1",
        created_at=now, updated_at=now, finished_at=now,
    ))
    for call in (lambda: mgr.retry("task_20260101000000_0000abcd"), lambda: mgr.resume("task_20260101000000_0000abcd", "x", None),
                 lambda: mgr.send_message("task_20260101000000_0000abcd", "x")):
        with pytest.raises(BridgeError) as err:
            await call()
        assert err.value.code == "capability_not_supported"
    mgr.storage.close()
