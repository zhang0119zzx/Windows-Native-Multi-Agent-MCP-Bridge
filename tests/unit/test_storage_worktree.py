from __future__ import annotations

from pathlib import Path

import pytest

from agent_bridge.errors import BridgeError
from agent_bridge.models import TaskRecord, TaskStatus as S
from agent_bridge.storage.sqlite import Storage
from agent_bridge.workspace.git_worktree import WorktreeManager, validate_ref

from ..conftest import git


def _record(task_id: str = "task_1", **kw) -> TaskRecord:
    base = dict(task_id=task_id, agent="a", title="t", prompt="p", status=S.QUEUED, permission_profile="read_only",
                workspace_mode="worktree", repository="C:/r", base_ref="HEAD", timeout_seconds=60,
                created_at="2026-01-01T00:00:00+00:00", updated_at="2026-01-01T00:00:00+00:00")
    base.update(kw)
    return TaskRecord(**base)


def test_storage_roundtrip_and_compare_and_set(tmp_path: Path) -> None:
    st = Storage(tmp_path / "db" / "x.sqlite")
    st.insert_task(_record(allowed_paths=["src"], changed_files=[{"status": "M", "path": "a.py"}]))
    r = st.get_task("task_1")
    assert r.status == S.QUEUED and r.allowed_paths == ["src"] and r.changed_files[0]["path"] == "a.py"
    assert not st.transition("task_1", S.SUCCEEDED)  # queued -> succeeded is illegal
    assert st.transition("task_1", S.STARTING)
    assert st.transition("task_1", S.RUNNING)
    assert st.transition("task_1", S.CANCELLED, error="x")
    assert not st.transition("task_1", S.SUCCEEDED)  # terminal stays terminal
    assert st.get_task("task_1").status == S.CANCELLED
    for i in range(5):
        st.add_event("task_1", "a", "agent.message", {"i": i, "text": "中文"})
    page, total = st.get_events("task_1", offset=2, limit=2)
    assert total == 5 and [e["payload"]["i"] for e in page] == [2, 3]
    assert st.last_event("task_1")["payload"]["i"] == 4
    tasks, total = st.list_tasks(statuses=["cancelled"])
    assert total == 1 and tasks[0].task_id == "task_1"
    st.register_instance("i1", 123, 1.0, "codex")
    assert st.list_instances()[0]["supervisor"] == "codex"
    st.close()


def test_validate_ref() -> None:
    for ok in ["HEAD", "main", "HEAD~1", "origin/main", "v1.0", "a" * 40]:
        validate_ref(ok)
    for bad in ["-x", "--output=x", "a b", "a..b", "x@{1}", "", "a\\b"]:
        with pytest.raises(BridgeError):
            validate_ref(bad)


async def test_worktree_create_diff_untracked_and_cleanup(git_repo: Path, tmp_path: Path) -> None:
    wm = WorktreeManager(tmp_path / "wt root")
    info = await wm.inspect_repository(str(git_repo))
    assert info.toplevel == git_repo.resolve() and not info.dirty
    base = await wm.resolve_commit(info.toplevel, "HEAD")
    path, branch = await wm.create(info.toplevel, "task_abc", base)
    assert branch == "agent/task_abc" and (path / "src" / "app.py").is_file()
    # user's main working tree is untouched
    assert git(git_repo, "status", "--porcelain") == ""

    (path / "src" / "app.py").write_text("print('changed')\n", encoding="utf-8")
    (path / "新文件.txt").write_text("hi\n", encoding="utf-8")
    (path / "README.md").unlink()
    changed = {c["path"]: c["status"] for c in await wm.changed_files(path, base)}
    assert changed == {"src/app.py": "M", "新文件.txt": "A", "README.md": "D"}
    full = await wm.diff(path, base)
    assert "+print('changed')" in full and "新文件.txt" in full
    stat = await wm.diff(path, base, stat_only=True)
    assert "3 files changed" in stat

    assert await wm.is_dirty(path)
    with pytest.raises(BridgeError):
        await wm.create(info.toplevel, "task_abc", base)  # path/branch already exist
    with pytest.raises(BridgeError):
        await wm.remove(info.toplevel, path, branch, force=False, delete_branch=False)  # dirty -> git refuses
    actions = await wm.remove(info.toplevel, path, branch, force=True, delete_branch=True)
    assert not path.exists() and any("deleted branch" in a for a in actions)
    assert "agent/task_abc" not in git(git_repo, "branch", "--list")


async def test_repository_validation(tmp_path: Path) -> None:
    wm = WorktreeManager(tmp_path / "wt")
    with pytest.raises(BridgeError) as exc:
        await wm.inspect_repository("relative/path")
    assert exc.value.code == "invalid_repository"
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(BridgeError) as exc:
        await wm.inspect_repository(str(plain))
    assert exc.value.code == "invalid_repository"
