"""MOCK integration tests: real TaskManager, real processes, real git, FAKE agent CLI.

These prove scheduling, isolation, timeouts, cancellation and recovery logic. They do NOT
prove that any real agent CLI works; see tests/e2e for real-agent tests.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_bridge.config import AgentConfig
from agent_bridge.errors import BridgeError
from agent_bridge.models import TaskRecord, TaskSpec, TaskStatus as S
from agent_bridge.processes.windows import is_same_process_alive, process_create_time

from ..conftest import fake_config, git, make_manager

TERMINAL = {"succeeded", "failed", "timed_out", "cancelled", "interrupted"}


def spec(repo: Path, prompt: str, agent: str = "fake1", **kw) -> TaskSpec:
    return TaskSpec(agent=agent, title=kw.pop("title", "test task"), prompt=prompt, repository=str(repo), **kw)


async def wait_for(mgr, task_id: str, statuses=TERMINAL, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = mgr.status(task_id)
        if st["status"] in statuses:
            return st
        await asyncio.sleep(0.1)
    raise AssertionError(f"{task_id} stuck in {mgr.status(task_id)['status']}")


async def wait_event(mgr, task_id: str, event_type: str, timeout: float = 20) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events, _ = mgr.storage.get_events(task_id, limit=500, event_types=[event_type])
        if events:
            return events[0]
        await asyncio.sleep(0.1)
    raise AssertionError(f"no {event_type} event for {task_id}")


async def test_dispatch_returns_immediately_then_succeeds_with_diff(manager, git_repo: Path) -> None:
    t0 = time.monotonic()
    out = await manager.dispatch(spec(
        git_repo, "implement\nFAKE:sleep=0.5\nFAKE:write=src/new.py:x = 1\nFAKE:write=docs/outside.md:oops",
        permission_profile="workspace_write", allowed_paths=["src"], acceptance_criteria=["new.py exists"],
    ))
    assert time.monotonic() - t0 < 3
    assert out["status"] == "queued" and out["branch"] == f"agent/{out['task_id']}"
    assert out["workspace"].endswith(out["task_id"])
    st = await wait_for(manager, out["task_id"])
    assert st["status"] == "succeeded", manager.storage.get_task(out["task_id"]).error
    res = await manager.result(out["task_id"])
    assert set(res["changed_files"]) == {"src/new.py", "docs/outside.md"}
    assert res["verification"]["allowed_paths_violations"] == ["docs/outside.md"]
    assert any("outside allowed_paths" in w for w in res["warnings"])
    assert res["session_id"].startswith("fake-session-")
    assert res["summary"].startswith("FAKE DONE")
    assert res["exit_code"] == 0 and res["commit_sha"] is None
    assert "UNTRUSTED" in res["worker_report"]["trust"]
    assert res["verification"]["tests_run_by_bridge"] is False
    diff = await manager.diff(out["task_id"], "full", 0, 50_000, None)
    assert "+x = 1" in diff["diff"] and "2 files changed" in diff["stat"]
    # the user's main working tree was not touched
    assert git(git_repo, "status", "--porcelain") == ""
    kinds = [e["event_type"] for e in manager.logs(out["task_id"], "events", 0, 200, None)["items"]]
    for k in ("task.created", "task.started", "agent.session", "agent.message", "task.completed"):
        assert k in kinds
    raw = manager.logs(out["task_id"], "stdout", 0, 200, None)
    assert raw["total"] > 0 and any('"type": "session"' in line for line in raw["items"])
    # the worker got the structured prompt and the read/write permission args
    argv = json.loads(next(l for l in raw["items"] if '"argv"' in l))["args"]
    assert "--rw" in argv


async def test_parallel_execution_across_agents(manager, git_repo: Path) -> None:
    t0 = time.monotonic()
    a = await manager.dispatch(spec(git_repo, "FAKE:sleep=2", agent="fake1"))
    b = await manager.dispatch(spec(git_repo, "FAKE:sleep=2", agent="fake2"))
    await asyncio.gather(wait_for(manager, a["task_id"]), wait_for(manager, b["task_id"]))
    elapsed = time.monotonic() - t0
    assert elapsed < 3.8, f"tasks did not run in parallel ({elapsed:.1f}s)"
    for t in (a, b):
        assert manager.status(t["task_id"])["status"] == "succeeded"


async def test_per_agent_limit_keeps_second_task_queued(manager, git_repo: Path) -> None:
    a = await manager.dispatch(spec(git_repo, "FAKE:sleep=2"))
    b = await manager.dispatch(spec(git_repo, "FAKE:sleep=0.1"))
    await wait_for(manager, a["task_id"], {"running"})
    await asyncio.sleep(0.5)
    assert manager.status(b["task_id"])["status"] == "queued"
    await wait_for(manager, b["task_id"])
    ra, rb = manager.storage.get_task(a["task_id"]), manager.storage.get_task(b["task_id"])
    assert rb.started_at >= ra.finished_at[:19]


async def test_timeout_kills_process_tree(manager, git_repo: Path) -> None:
    out = await manager.dispatch(spec(git_repo, "FAKE:spawn_child\nFAKE:sleep=60", timeout_seconds=3))
    child_event = await wait_event(manager, out["task_id"], "agent.tool_call")
    child = child_event["payload"]["pid"]
    created = process_create_time(child)
    st = await wait_for(manager, out["task_id"], timeout=20)
    assert st["status"] == "timed_out" and st["failure_kind"] == "timeout"
    await asyncio.sleep(0.5)
    assert not is_same_process_alive(child, created)


async def test_timeout_keeps_partial_worker_output(manager, git_repo: Path) -> None:
    """A timeout must not throw away what the worker already said: the answer is often written
    last, so a killed run still has the useful text in its buffer (this was the kiro case)."""
    out = await manager.dispatch(spec(git_repo, "FAKE:spam=5\nFAKE:sleep=60", timeout_seconds=3))
    st = await wait_for(manager, out["task_id"], timeout=20)
    assert st["status"] == "timed_out" and st["failure_kind"] == "timeout"
    res = await manager.result(out["task_id"])
    assert res["status"] == "timed_out"
    assert res["summary"].startswith("[partial]")
    assert "line 4" in res["summary"], res["summary"]
    assert any("[partial]" in w for w in res["warnings"])
    assert "resume_task" in res["error"]["message"]


async def test_cancel_running_task_kills_tree_and_is_idempotent(manager, git_repo: Path) -> None:
    out = await manager.dispatch(spec(git_repo, "FAKE:spawn_child\nFAKE:sleep=60"))
    child = (await wait_event(manager, out["task_id"], "agent.tool_call"))["payload"]["pid"]
    created = process_create_time(child)
    assert is_same_process_alive(child, created)
    res = await manager.cancel(out["task_id"])
    assert res["status"] == "cancelled"
    await asyncio.sleep(0.5)
    assert not is_same_process_alive(child, created)
    again = await manager.cancel(out["task_id"])
    assert again["already_finished"] is True and again["status"] == "cancelled"


async def test_cancel_queued_task_never_starts(manager, git_repo: Path) -> None:
    a = await manager.dispatch(spec(git_repo, "FAKE:sleep=3"))
    b = await manager.dispatch(spec(git_repo, "FAKE:sleep=0.1"))
    await wait_for(manager, a["task_id"], {"running"})
    res = await manager.cancel(b["task_id"])
    assert res["status"] == "cancelled"
    assert manager.storage.get_task(b["task_id"]).started_at is None
    await manager.cancel(a["task_id"])


async def test_failure_is_classified(manager, git_repo: Path) -> None:
    out = await manager.dispatch(spec(git_repo, "FAKE:fail=Error: not logged in, please log in"))
    st = await wait_for(manager, out["task_id"])
    res = await manager.result(out["task_id"])
    assert st["status"] == "failed" and res["exit_code"] == 3
    assert res["error"]["kind"] == "auth_required"


async def test_missing_cli_is_reported(tmp_path: Path, git_repo: Path) -> None:
    cfg = fake_config(tmp_path, ghost=AgentConfig(adapter="fake_adapter:FakeAdapter", executable=r"C:\no\such\agent.exe"))
    mgr = make_manager(cfg)
    await mgr.start()
    try:
        out = await mgr.dispatch(spec(git_repo, "x", agent="ghost"))
        await wait_for(mgr, out["task_id"])
        res = await mgr.result(out["task_id"])
        assert res["status"] == "failed" and res["error"]["kind"] == "cli_not_found"
        health = await mgr.health("ghost")
        assert health["agents"][0]["status"] == "not_installed"
    finally:
        await mgr.shutdown()
        mgr.storage.close()


async def test_self_dispatch_and_recursion_guards(manager, git_repo: Path, monkeypatch) -> None:
    manager.supervisor = "fake1"
    with pytest.raises(BridgeError) as exc:
        await manager.dispatch(spec(git_repo, "x", agent="fake1"))
    assert exc.value.code == "self_dispatch_forbidden"
    manager.supervisor = "sup"
    monkeypatch.setenv("AGENT_BRIDGE_PARENT_TASK_ID", "task_parent")
    with pytest.raises(BridgeError) as exc:
        await manager.dispatch(spec(git_repo, "x", agent="fake2"))
    assert exc.value.code == "recursive_dispatch_forbidden"
    with pytest.raises(BridgeError):
        await manager.retry("task_missing")


async def test_worker_descendants_detected_via_job_even_without_env(manager, git_repo: Path) -> None:
    out = await manager.dispatch(spec(git_repo, "FAKE:env=AGENT_BRIDGE_PARENT_TASK_ID\nFAKE:detect"))
    await wait_for(manager, out["task_id"])
    texts = [e["payload"]["text"] for e in manager.logs(out["task_id"], "events", 0, 200, ["agent.message"])["items"]]
    assert f"AGENT_BRIDGE_PARENT_TASK_ID={out['task_id']}" in texts
    detect = next(t for t in texts if t.startswith("DETECT:"))
    assert detect.startswith("DETECT:True") and "job object" in detect and "environment" not in detect


async def test_shared_workspace_rules(manager, git_repo: Path) -> None:
    with pytest.raises(BridgeError) as exc:
        await manager.dispatch(spec(git_repo, "x", workspace_mode="shared", permission_profile="workspace_write"))
    assert exc.value.code == "shared_write_forbidden"
    out = await manager.dispatch(spec(git_repo, "FAKE:unicode", workspace_mode="shared"))
    assert out["branch"] is None and Path(out["workspace"]) == git_repo.resolve()
    await wait_for(manager, out["task_id"])
    texts = [e["payload"]["text"] for e in manager.logs(out["task_id"], "events", 0, 50, ["agent.message"])["items"]]
    assert any("中文输出 ✓" in t and "示例 repo" in t for t in texts)
    with pytest.raises(BridgeError) as exc:
        await manager.diff(out["task_id"], "summary", 0, 1000, None)
    assert exc.value.code == "no_worktree"


async def test_invalid_requests_fail_fast(manager, git_repo: Path, tmp_path: Path) -> None:
    cases = [
        (spec(git_repo, "x", agent="nobody"), "unknown_agent"),
        (spec(tmp_path / "not-a-repo", "x"), "invalid_repository"),
        (spec(git_repo, "x", base_ref="--upload-pack=evil"), "invalid_base_ref"),
        (spec(git_repo, "x", base_ref="no-such-branch"), "invalid_base_ref"),
        (spec(git_repo, "x", allowed_paths=["../escape"]), "invalid_allowed_paths"),
        (spec(git_repo, "x", permission_profile="admin"), "invalid_permission_profile"),
        (spec(git_repo, "x", permission_profile="custom"), "invalid_permission_profile"),
        (spec(git_repo, "x", model="--dangerously-skip-permissions"), "invalid_model"),
        (spec(git_repo, "x", timeout_seconds=10**7), "invalid_timeout"),
    ]
    (tmp_path / "not-a-repo").mkdir()
    for s, code in cases:
        with pytest.raises(BridgeError) as exc:
            await manager.dispatch(s)
        assert exc.value.code == code, (s, exc.value)
    assert manager.storage.list_tasks()[1] == 0


async def test_dangerous_custom_flags_are_rejected(tmp_path: Path, git_repo: Path) -> None:
    cfg = fake_config(tmp_path, risky=AgentConfig(adapter="fake_adapter:FakeAdapter", permission_args={"custom": ["--dangerously-skip-permissions"]}))
    mgr = make_manager(cfg)
    await mgr.start()
    try:
        with pytest.raises(BridgeError) as exc:
            await mgr.dispatch(spec(git_repo, "x", agent="risky", permission_profile="custom"))
        assert exc.value.code == "dangerous_flags_forbidden"
    finally:
        await mgr.shutdown()
        mgr.storage.close()


async def test_batch_reports_items_independently(manager, git_repo: Path, tmp_path: Path) -> None:
    res = await manager.dispatch_batch([
        spec(git_repo, "FAKE:sleep=0.2", agent="fake1", permission_profile="workspace_write", allowed_paths=["src"]),
        spec(git_repo, "x", agent="nobody"),
        spec(git_repo, "FAKE:sleep=0.2", agent="fake2", permission_profile="workspace_write", allowed_paths=["src/app.py"]),
        spec(tmp_path, "x", agent="fake2"),
    ])
    assert res["dispatched"] == 2 and res["failed"] == 2
    assert [r["ok"] for r in res["results"]] == [True, False, True, False]
    assert res["results"][1]["error"]["code"] == "unknown_agent"
    assert any("overlapping" in w for w in res["warnings"])
    ids = [r["task_id"] for r in res["results"] if r["ok"]]
    done = await manager.wait(ids, 30, "all")
    assert done["completed"] and all(t["status"] == "succeeded" for t in done["tasks"])
    assert len({manager.storage.get_task(i).workspace for i in ids}) == 2  # separate worktrees


async def test_wait_any_and_timeout(manager, git_repo: Path) -> None:
    a = await manager.dispatch(spec(git_repo, "FAKE:sleep=0.2", agent="fake1"))
    b = await manager.dispatch(spec(git_repo, "FAKE:sleep=20", agent="fake2"))
    res = await manager.wait([a["task_id"], b["task_id"]], 15, "any")
    assert res["completed"] and {t["task_id"]: t["status"] for t in res["tasks"]}[a["task_id"]] == "succeeded"
    t0 = time.monotonic()
    res = await manager.wait([b["task_id"]], 1, "all")
    assert not res["completed"] and time.monotonic() - t0 < 3
    await manager.cancel(b["task_id"])


async def test_resume_continues_session_in_same_worktree(manager, git_repo: Path) -> None:
    first = await manager.dispatch(spec(git_repo, "FAKE:write=src/a.py:1", permission_profile="workspace_write"))
    await wait_for(manager, first["task_id"])
    session = manager.storage.get_task(first["task_id"]).session_id
    second = await manager.resume(first["task_id"], "please fix\nFAKE:write=src/b.py:2", None)
    assert second["kind"] == "resume" and second["parent_task_id"] == first["task_id"]
    assert second["workspace"] == first["workspace"]
    await wait_for(manager, second["task_id"])
    res = await manager.result(second["task_id"])
    assert res["status"] == "succeeded" and res["session_id"] == session
    assert set(res["changed_files"]) == {"src/a.py", "src/b.py"}
    argv = json.loads(next(l for l in manager.logs(second["task_id"], "stdout", 0, 50, None)["items"] if '"argv"' in l))["args"]
    assert argv[argv.index("--resume") + 1] == session
    # send_message on a finished task resumes it as well
    third = await manager.send_message(second["task_id"], "one more")
    assert third["kind"] == "resume"
    await wait_for(manager, third["task_id"])


async def test_send_message_to_running_task_is_explicitly_unsupported(manager, git_repo: Path) -> None:
    out = await manager.dispatch(spec(git_repo, "FAKE:sleep=10"))
    await wait_for(manager, out["task_id"], {"running"})
    with pytest.raises(BridgeError) as exc:
        await manager.send_message(out["task_id"], "hi")
    assert exc.value.code == "capability_not_supported"
    with pytest.raises(BridgeError) as exc:
        await manager.resume(out["task_id"], "hi", None)
    assert exc.value.code == "task_active"
    await manager.cancel(out["task_id"])


async def test_retry_uses_new_worktree_and_is_limited(tmp_path: Path, git_repo: Path) -> None:
    cfg = fake_config(tmp_path)
    cfg.bridge.max_retries_per_task = 1
    mgr = make_manager(cfg)
    await mgr.start()
    try:
        first = await mgr.dispatch(spec(git_repo, "FAKE:fail=boom", permission_profile="workspace_write"))
        await wait_for(mgr, first["task_id"])
        retry = await mgr.retry(first["task_id"])
        assert retry["kind"] == "retry" and retry["workspace"] != first["workspace"]
        assert retry["base_commit"] == first["base_commit"]
        await wait_for(mgr, retry["task_id"])
        with pytest.raises(BridgeError) as exc:
            await mgr.retry(retry["task_id"])
        assert exc.value.code == "retry_limit_exceeded"
    finally:
        await mgr.shutdown()
        mgr.storage.close()


async def test_cleanup_protects_uncommitted_work(manager, git_repo: Path) -> None:
    out = await manager.dispatch(spec(git_repo, "FAKE:write=src/x.py:1", permission_profile="workspace_write"))
    await wait_for(manager, out["task_id"])
    with pytest.raises(BridgeError) as exc:
        await manager.cleanup(out["task_id"], force=False, delete_branch=True)
    assert exc.value.code == "workspace_dirty"
    res = await manager.cleanup(out["task_id"], force=True, delete_branch=True)
    assert not Path(out["workspace"]).exists()
    assert any("deleted branch" in a for a in res["actions"])
    again = await manager.cleanup(out["task_id"], force=True, delete_branch=True)
    assert again["actions"] == []


async def test_secrets_are_redacted_everywhere(manager, git_repo: Path) -> None:
    out = await manager.dispatch(spec(git_repo, "FAKE:secret"))
    await wait_for(manager, out["task_id"])
    blobs = [json.dumps(manager.logs(out["task_id"], s, 0, 200, None)) for s in ("events", "stdout")]
    blobs.append(json.dumps(await manager.result(out["task_id"])))
    for blob in blobs:
        assert "sk-proj-abcdefghij" not in blob
    assert "[REDACTED]" in blobs[0]


async def test_large_output_does_not_block(manager, git_repo: Path) -> None:
    out = await manager.dispatch(spec(git_repo, "FAKE:spam=3000"))
    st = await wait_for(manager, out["task_id"], timeout=60)
    assert st["status"] == "succeeded" and st["event_count"] > 3000


async def test_shutdown_marks_running_tasks_interrupted_and_keeps_session(tmp_path: Path, git_repo: Path) -> None:
    mgr = make_manager(fake_config(tmp_path))
    await mgr.start()
    out = await mgr.dispatch(spec(git_repo, "FAKE:sleep=60"))
    await wait_event(mgr, out["task_id"], "agent.session")
    await mgr.shutdown()
    record = mgr.storage.get_task(out["task_id"])
    assert record.status == S.INTERRUPTED and record.session_id
    mgr.storage.close()


async def test_restart_recovers_orphans_and_kills_leftover_worker(tmp_path: Path) -> None:
    cfg = fake_config(tmp_path)
    mgr = make_manager(cfg)
    sleeper = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(600)"])
    try:
        created = process_create_time(sleeper.pid)
        mgr.storage.register_instance("inst_dead", 999_999, 1.0, "codex")
        now = "2026-01-01T00:00:00+00:00"
        for tid, status, pid in (("task_orphan_run", S.RUNNING, sleeper.pid), ("task_orphan_q", S.QUEUED, None)):
            mgr.storage.insert_task(TaskRecord(
                task_id=tid, agent="fake1", title="t", prompt="p", status=status, permission_profile="read_only",
                workspace_mode="worktree", repository=str(tmp_path), base_ref="HEAD", timeout_seconds=60,
                owner_instance="inst_dead", pid=pid, pid_created=created if pid else None, created_at=now, updated_at=now,
            ))
        recovered = await mgr.start()
        assert set(recovered) == {"task_orphan_run", "task_orphan_q"}
        for tid in recovered:
            r = mgr.storage.get_task(tid)
            assert r.status == S.INTERRUPTED and r.failure_kind == "interrupted"
        sleeper.wait(timeout=10)
        assert not is_same_process_alive(sleeper.pid, created)
        assert all(i["instance_id"] != "inst_dead" for i in mgr.storage.list_instances())
    finally:
        if sleeper.poll() is None:
            sleeper.kill()
        await mgr.shutdown()
        mgr.storage.close()


async def test_queue_limit(tmp_path: Path, git_repo: Path) -> None:
    cfg = fake_config(tmp_path)
    cfg.bridge.max_queued_tasks = 1
    mgr = make_manager(cfg)
    await mgr.start()
    try:
        a = await mgr.dispatch(spec(git_repo, "FAKE:sleep=5"))
        await wait_for(mgr, a["task_id"], {"running"})
        await mgr.dispatch(spec(git_repo, "FAKE:sleep=5"))
        with pytest.raises(BridgeError) as exc:
            await mgr.dispatch(spec(git_repo, "FAKE:sleep=5"))
        assert exc.value.code == "queue_full"
    finally:
        await mgr.shutdown()
        mgr.storage.close()
