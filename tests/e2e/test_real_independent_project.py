"""REAL end-to-end in an INDEPENDENT project (not this repository), driven by a headless Supervisor.

The project must already be registered with `scripts/register-mcp.ps1 -Client <sup> -Scope workspace`
(so the Supervisor loads AgentBridge from the project's own MCP config) and, for Codex, trusted.
The Supervisor dispatches two parallel write tasks; the test then verifies everything itself from
the bridge database and by running the project's tests in each worktree (independent acceptance).

    $env:AGENT_BRIDGE_REAL_PROJECT = "D:\\AgentBridge-E2E\\独立项目 todo"
    $env:AGENT_BRIDGE_REAL_PROJECT_SUPERVISOR = "antigravity"        # or codex
    $env:AGENT_BRIDGE_REAL_WORKERS = "codex,kiro"
    uv run pytest -m real_agent tests/e2e/test_real_independent_project.py -v -s
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent_bridge.processes.windows import resolve_executable
from agent_bridge.storage.sqlite import Storage

pytestmark = pytest.mark.real_agent

PROJECT = os.environ.get("AGENT_BRIDGE_REAL_PROJECT")
SUPERVISOR = os.environ.get("AGENT_BRIDGE_REAL_PROJECT_SUPERVISOR", "")
WORKERS = [w.strip() for w in os.environ.get("AGENT_BRIDGE_REAL_WORKERS", "").split(",") if w.strip()]
DATA_DIR = Path(os.environ.get("AGENT_BRIDGE_REAL_DATA_DIR", str(Path(os.environ.get("LOCALAPPDATA", "")) / "AgentBridge")))

FEATURES = {
    "codex": ("src/stats.js", "test/stats.test.js",
              "Create src/stats.js exporting countOpen(items) that returns how many items have done === false, and "
              "test/stats.test.js (node:test + node:assert, same style as test/todo.test.js) checking countOpen on a "
              "list with one open and one done item. Do not modify existing files."),
    "kiro": ("src/format.js", "test/format.test.js",
             "Create src/format.js exporting formatItem(item) that returns '[ ] <title>' for open items and '[x] <title>' "
             "for done items, and test/format.test.js (node:test + node:assert, same style as test/todo.test.js) checking "
             "both cases. Do not modify existing files."),
    "antigravity": ("src/search.js", "test/search.test.js",
                    "Create src/search.js exporting findByTitle(items, text) that returns the items whose title contains text "
                    "(case-insensitive), and test/search.test.js (node:test + node:assert, same style as test/todo.test.js). "
                    "Do not modify existing files."),
}


def _supervisor_command(prompt: str) -> tuple[list[str], bytes]:
    if SUPERVISOR == "codex":
        exe = resolve_executable(r"%LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe")
        args = [exe.path, "exec", "--json", "--color", "never", "-C", PROJECT,
                "-c", "sandbox_mode=read-only", "-c", "approval_policy=never",
                "-c", 'mcp_servers.agent-bridge.default_tools_approval_mode="approve"', "-"]
        return args, prompt.encode("utf-8")
    if SUPERVISOR == "kiro":
        exe = resolve_executable(r"%LOCALAPPDATA%\Kiro-Cli\kiro-cli.exe")
        # Kiro CLI as Supervisor: loads <project>\.kiro\settings\mcp.json; trust only the AgentBridge tools.
        args = [exe.path, "chat", "--v3", "--no-interactive", "--output-format", "stream-json",
                "--require-mcp-startup", "--trust-tools=@agent-bridge"]
        return args, prompt.encode("utf-8")
    if SUPERVISOR == "antigravity":
        exe = resolve_executable(r"%LOCALAPPDATA%\agy\bin\agy.exe")
        # Allow this Supervisor run to call AgentBridge tools (headless mode cannot answer prompts).
        settings = {"permissions": {"allow": ["mcp(agent-bridge/*)"]}}
        args = [exe.path, "--input-format", "stream-json", "--output-format", "stream-json",
                "--mode", "plan", "--settings", json.dumps(settings)]
        msg = {"event": "user", "message": {"content": prompt}}
        return args, (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
    pytest.skip(f"unsupported headless supervisor {SUPERVISOR!r}")
    raise AssertionError


def _tool_calls(stdout: str) -> list[str]:
    names = []
    for line in stdout.splitlines():
        if not line.startswith("{"):
            continue
        obj = json.loads(line)
        item = obj.get("item") or {}
        if obj.get("type") == "item.completed" and item.get("type") == "mcp_tool_call":
            names.append(f"{item.get('tool')}:{item.get('status')}")
        update = (obj.get("data") or {}).get("update") or {}
        if obj.get("type") == "sessionUpdate" and update.get("sessionUpdate") == "tool_call":
            names.append(f"{update.get('title')}:call")
        step = obj.get("step_update") or {}
        info = step.get("tool_info") or {}
        if step.get("step_type") == "tool" and step.get("state") in ("DONE", "ERROR"):
            params = info.get("parameters") or {}
            if info.get("name") == "call_mcp_tool" or str(step.get("tool_name", "")).startswith("mcp_"):
                names.append(f"{params.get('ToolName') or step.get('tool_name')}:{step.get('state')}")
    return names


def test_independent_project_supervisor_parallel_workers(tmp_path: Path) -> None:
    if not (PROJECT and SUPERVISOR and WORKERS):
        pytest.skip("set AGENT_BRIDGE_REAL_PROJECT, AGENT_BRIDGE_REAL_PROJECT_SUPERVISOR and AGENT_BRIDGE_REAL_WORKERS")
    project = Path(PROJECT)
    head_before = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, capture_output=True, text=True).stdout.strip()
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    tasks = []
    for w in WORKERS:
        src, test, text = FEATURES[w]
        tasks.append({"agent": w, "title": f"{w}: {src}", "repository": str(project), "permission_profile": "workspace_write",
                      "allowed_paths": [src, test], "timeout_seconds": 900, "prompt": text,
                      "acceptance_criteria": [f"{src} and {test} exist", "node test/run.js passes"]})
    prompt = (
        "# AgentBridge integration test. You are the supervisor. Use ONLY the agent-bridge MCP tools; do not edit "
        "files or run commands yourself.\n"
        "1. Call list_agents.\n"
        f"2. Call dispatch_batch with exactly this tasks array: {json.dumps(tasks, ensure_ascii=False)}\n"
        "3. Call wait_tasks with the returned task_ids and timeout_seconds=150. Repeat until completed is true.\n"
        "4. Call get_task_diff (mode summary) for each task.\n"
        f"5. Call dispatch_task with agent='{SUPERVISOR}', title='self', prompt='noop', repository={json.dumps(str(project), ensure_ascii=False)} "
        "and note the error.\n"
        'Finally reply with one JSON object: {"task_ids": [...], "statuses": {...}, "self_dispatch_error": "..."}'
    )
    args, stdin = _supervisor_command(prompt)
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_BRIDGE_PARENT")}
    proc = subprocess.run(args, input=stdin, capture_output=True, cwd=project, timeout=2400, env=env)
    out = proc.stdout.decode("utf-8", "replace")
    (tmp_path / f"{SUPERVISOR}_supervisor.jsonl").write_text(out, encoding="utf-8")
    calls = _tool_calls(out)
    print(f"\n{SUPERVISOR} exit {proc.returncode}; agent-bridge tool calls: {calls}", file=sys.stderr)
    assert proc.returncode == 0, out[-3000:] + proc.stderr.decode("utf-8", "replace")[-2000:]

    storage = Storage(DATA_DIR / "agent_bridge.sqlite")
    try:
        records = [r for r in storage.list_tasks(limit=200)[0] if r.created_at >= started and r.repository == str(project.resolve())]
        by_agent = {r.agent: r for r in records}
        assert set(WORKERS) <= set(by_agent), (calls, [r.agent for r in records])
        assert SUPERVISOR not in by_agent, "self-dispatch must be rejected"
        for w in WORKERS:
            r = by_agent[w]
            src, test, _ = FEATURES[w]
            assert r.status.value == "succeeded", (w, r.status, r.failure_kind, r.error)
            assert sorted(c["path"] for c in r.changed_files) == sorted([src, test]), (w, r.changed_files)
            others = [FEATURES[o][0] for o in WORKERS if o != w]
            assert not any((Path(r.workspace) / o).exists() for o in others), "worktrees are not isolated"
            # independent acceptance: run the project's own tests in the worker's worktree
            run = subprocess.run(["node", "test/run.js"], cwd=r.workspace, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            summary = [ln for ln in run.stdout.splitlines() if " tests " in ln or " pass " in ln or " fail " in ln]
            print(f"[{w}] node test/run.js exit={run.returncode} {ascii(summary)}", file=sys.stderr)
            assert run.returncode == 0, run.stdout + run.stderr
        rs = [by_agent[w] for w in WORKERS]
        assert max(r.started_at for r in rs) <= min(r.finished_at for r in rs), "runs did not overlap"
    finally:
        storage.close()
    status = subprocess.run(["git", "status", "--porcelain"], cwd=project, capture_output=True, text=True).stdout
    head_after = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, capture_output=True, text=True).stdout.strip()
    assert status == "" and head_after == head_before, "the project's own working tree must stay untouched"
