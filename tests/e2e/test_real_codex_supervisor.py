"""REAL end-to-end: Codex is the Supervisor and drives AgentBridge through MCP.

Codex runs headless (`codex exec`) in this repository, which carries the project-level
registration `.codex/config.toml` (created by `register-mcp.ps1 -Client codex -Scope workspace`;
the project must be trusted in Codex). For isolation the test overrides only the server's
`--data-dir` with `-c`, and approves AgentBridge tools for this one run.

Opt in (consumes quota on Codex and on every worker):

    $env:AGENT_BRIDGE_REAL_CODEX_SUPERVISOR_WORKERS = "kiro,antigravity"
    uv run pytest -m real_agent tests/e2e/test_real_codex_supervisor.py -v -s
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_bridge.processes.windows import resolve_executable
from agent_bridge.storage.sqlite import Storage

pytestmark = pytest.mark.real_agent

ROOT = Path(__file__).resolve().parents[2]
WORKERS = [w.strip() for w in os.environ.get("AGENT_BRIDGE_REAL_CODEX_SUPERVISOR_WORKERS", "").split(",") if w.strip()]


def _codex() -> str:
    found = resolve_executable(os.environ.get("AGENT_BRIDGE_CODEX_EXE", r"%LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe"))
    if not found:
        pytest.skip("codex.exe not found")
    return found.path


def test_codex_supervisor_dispatches_to_workers(tmp_path: Path, git_repo: Path) -> None:
    if not WORKERS:
        pytest.skip("set AGENT_BRIDGE_REAL_CODEX_SUPERVISOR_WORKERS to run")
    if not (ROOT / ".codex" / "config.toml").is_file():
        pytest.skip("project-level Codex registration missing: run scripts/register-mcp.ps1 -Client codex -Scope workspace")
    data_dir = tmp_path / "bridge-data"
    config = os.environ.get("AGENT_BRIDGE_REAL_CONFIG", str(Path(os.environ["LOCALAPPDATA"]) / "AgentBridge" / "agents.toml"))
    server_args = ["-m", "agent_bridge.server", "--supervisor", "codex", "--data-dir", str(data_dir), "--config", config]
    tasks = [
        {
            "agent": w, "title": f"create from_{w}.txt", "repository": str(git_repo),
            "permission_profile": "workspace_write", "allowed_paths": [f"from_{w}.txt"], "timeout_seconds": 900,
            "prompt": f"Create a file named from_{w}.txt in the current directory containing exactly one line: {w}. "
                      "Do not modify any other file.",
        }
        for w in WORKERS
    ]
    prompt = (
        "You are the supervisor in an AgentBridge integration test. Use ONLY the agent-bridge MCP tools; "
        "do not edit files or run shell commands yourself.\n"
        "1. Call list_agents.\n"
        f"2. Call dispatch_batch with exactly this tasks array: {json.dumps(tasks, ensure_ascii=False)}\n"
        "3. Call wait_tasks with the returned task_ids and timeout_seconds=240. Repeat until completed is true.\n"
        "4. Call get_task_diff (mode summary) for each task.\n"
        "5. Call dispatch_task with agent='codex', title='self', prompt='noop', repository="
        f"{json.dumps(str(git_repo), ensure_ascii=False)} and note the error text.\n"
        'Finally reply with one JSON object: {"task_ids": [...], "statuses": {...}, "self_dispatch_error": "..."}'
    )
    args = [
        _codex(), "exec", "--json", "--color", "never", "-C", str(ROOT),
        "-c", "sandbox_mode=read-only", "-c", "approval_policy=never",
        "-c", "mcp_servers.agent-bridge.args=" + json.dumps(server_args),
        "-c", 'mcp_servers.agent-bridge.default_tools_approval_mode="approve"',
        "-",
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_BRIDGE_PARENT")}
    proc = subprocess.run(args, input=prompt.encode("utf-8"), capture_output=True, cwd=ROOT, timeout=1800, env=env)
    lines = [json.loads(l) for l in proc.stdout.decode("utf-8", "replace").splitlines() if l.startswith("{")]
    (tmp_path / "codex_supervisor.jsonl").write_bytes(proc.stdout)
    calls = [
        it["item"] for it in lines
        if it.get("type") == "item.completed" and (it.get("item") or {}).get("type") == "mcp_tool_call"
    ]
    summary = [(c.get("server"), c.get("tool"), c.get("status")) for c in calls]
    print("codex exit", proc.returncode, "mcp calls:", summary, file=sys.stderr)
    assert proc.returncode == 0, proc.stdout.decode("utf-8", "replace")[-3000:] + proc.stderr.decode("utf-8", "replace")[-2000:]
    used = {c.get("tool") for c in calls if c.get("server") == "agent-bridge"}
    assert {"list_agents", "dispatch_batch", "wait_tasks", "get_task_diff", "dispatch_task"} <= used, summary

    # Verify independently from the bridge's own database, not from Codex's reply.
    storage = Storage(data_dir / "agent_bridge.sqlite")
    try:
        records, _ = storage.list_tasks(limit=50)
        by_agent = {r.agent: r for r in records}
        assert set(WORKERS) <= set(by_agent), [r.agent for r in records]
        assert "codex" not in by_agent, "self-dispatch to the supervisor must be rejected"
        workspaces = set()
        for w in WORKERS:
            r = by_agent[w]
            assert r.status.value == "succeeded", (w, r.status, r.failure_kind, r.error)
            assert [c["path"] for c in r.changed_files] == [f"from_{w}.txt"], r.changed_files
            assert (Path(r.workspace) / f"from_{w}.txt").read_text(encoding="utf-8").strip() == w
            workspaces.add(r.workspace)
        assert len(workspaces) == len(WORKERS)
        for w in WORKERS:  # each worktree contains only its own worker's file
            others = [o for o in WORKERS if o != w]
            assert not any((Path(by_agent[w].workspace) / f"from_{o}.txt").exists() for o in others)
        if len(WORKERS) > 1:
            records = [by_agent[w] for w in WORKERS]
            latest_start = max(r.started_at for r in records)
            earliest_end = min(r.finished_at for r in records)
            assert latest_start <= earliest_end, "worker runs did not overlap (not parallel)"
        assert subprocess.run(["git", "status", "--porcelain"], cwd=git_repo, capture_output=True, text=True).stdout == ""
    finally:
        storage.close()
