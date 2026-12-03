"""Productivity records are additive, immutable, idempotent and transactional."""

import sqlite3

import pytest

from agent_bridge.errors import BridgeError
from agent_bridge.storage.sqlite import Storage
from agent_bridge.models import TaskRecord


def test_productivity_persistence_and_scope(tmp_path):
    path = tmp_path / "db.sqlite"
    # Re-create the v4 layout, retaining an existing task row.
    old = Storage(path)
    old.insert_task(TaskRecord(task_id="legacy", agent="a", title="t", prompt="p",
                               status="queued", permission_profile="read_only", workspace_mode="worktree",
                               repository="C:/repo", base_ref="HEAD", timeout_seconds=60,
                               created_at="2026-01-01T00:00:00+00:00", updated_at="2026-01-01T00:00:00+00:00"))
    old.close()
    with sqlite3.connect(path) as conn:
        for table in ("workflow_tasks", "workflow_reports", "task_acceptance"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("PRAGMA user_version=4")
    st = Storage(path)
    try:
        assert st.get_task("legacy").status == "queued"
        assert st.get_acceptance("legacy") is None
        first = st.record_acceptance("task_1", "sup", "accepted", "tests passed")
        assert st.record_acceptance("task_1", "sup", "accepted", "tests passed") == first
        with pytest.raises(BridgeError, match="report_conflict"):
            st.record_acceptance("task_1", "sup", "rejected", "different")
        report = {"workflow_id": "wf1", "task_ids": ["task_1"], "elapsed_seconds": None}
        saved = st.record_workflow("C:/repo", "sup", report)
        assert st.record_workflow("C:/repo", "sup", report) == saved
        with pytest.raises(BridgeError, match="report_conflict"):
            st.record_workflow("C:/repo", "sup", {**report, "elapsed_seconds": 2})
        with pytest.raises(BridgeError, match="report_conflict"):
            st.record_workflow("C:/repo", "sup", {"workflow_id": "wf2", "task_ids": ["task_2", "task_1"]})
        # Failed write did not claim task_2.
        st.record_workflow("C:/repo", "sup", {"workflow_id": "wf2", "task_ids": ["task_2"]})
        assert st.list_workflows("C:/other", "sup", 10, 0)[1] == 0
        assert st.list_workflows("C:/repo", "other", 10, 0)[1] == 0
    finally:
        st.close()
    st = Storage(path)
    try:
        items, total = st.list_workflows("C:/repo", "sup", 10, 0)
        assert total == 2
        assert next(x for x in items if x["workflow_id"] == "wf1")["elapsed_seconds"] is None
        assert st.get_acceptance("task_1") == first
        assert st.get_acceptance("missing") is None
    finally:
        st.close()
