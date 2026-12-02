"""Save evidence for specific tasks' worktrees, then remove them through TaskManager.cleanup.

    .venv\\Scripts\\python.exe scripts\\archive_and_cleanup_demo.py <out.md> <data_dir>=<task_id>[,<task_id>] ...

Only the named tasks are touched. For each: status, outcome levels, changed files, full diff, and the
result of `python -m unittest discover` in the worktree are written to <out.md> FIRST; cleanup runs
only after the evidence file has been written. force=True is used because demo results are never
integrated; that is why every task must be named explicitly.

WARNING: running the tests executes worker-written code on this machine without isolation. Use it only
for tasks whose diff you have reviewed (here: AgentBridge's own demo and test tasks).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

from agent_bridge.adapters.registry import AgentRegistry
from agent_bridge.config import load_config
from agent_bridge.scheduler.manager import TaskManager
from agent_bridge.storage.sqlite import Storage


def run_tests(workspace: Path) -> str:
    proc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-v"], cwd=workspace, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=300)
    for cache in workspace.rglob("__pycache__"):
        for f in cache.iterdir():
            f.unlink()
        cache.rmdir()
    return f"exit {proc.returncode}\n{(proc.stdout + proc.stderr).strip()[-4000:]}"


async def main(out: Path, specs: list[str]) -> None:
    sections: list[str] = ["# Demo worktree evidence (saved before cleanup)\n"]
    plans: list[tuple[TaskManager, str]] = []
    for spec in specs:
        data_dir, _, ids = spec.partition("=")
        config = load_config(None, data_dir)
        tm = TaskManager(config, Storage(config.db_path), AgentRegistry(config), supervisor=None, instance_id="archive")
        for task_id in ids.split(","):
            r = tm._get(task_id)
            res = await tm.result(task_id)
            try:
                diff = (await tm.diff(task_id, "full", 0, 200_000, None)).get("diff") or "(no changes)"
            except Exception as exc:  # noqa: BLE001
                diff = f"(diff unavailable: {exc})"
            tests = run_tests(Path(r.workspace)) if r.workspace and Path(r.workspace).is_dir() else "(no worktree)"
            sections += [
                f"## {task_id} — {r.agent} — {r.title}\n",
                f"- data dir: `{data_dir}`\n- repository: `{r.repository}`\n- worktree: `{r.workspace}`\n- branch: `{r.branch}`",
                f"- status: **{r.status.value}**, profile `{r.permission_profile}`, failure_kind `{r.failure_kind}`\n",
                "### Outcome\n```json\n" + json.dumps(res["outcome"], ensure_ascii=False, indent=2) + "\n```\n",
                "### Changed files\n" + ("\n".join(f"- {c['status']} `{c['path']}`" for c in r.changed_files) or "(none)") + "\n",
                "### Diff\n```diff\n" + diff + "\n```\n",
                "### Tests run in the worktree (`python -m unittest discover -v`)\n```text\n" + tests + "\n```\n",
            ]
            plans.append((tm, task_id))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(sections), encoding="utf-8")
    print(f"evidence written: {out}")
    for tm, task_id in plans:
        result = await tm.cleanup(task_id, force=True, delete_branch=True)
        print(task_id, "->", "; ".join(result.get("actions") or []) or result.get("note"))


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2:]))
