"""Productivity records are additive, immutable, idempotent and transactional."""

import sqlite3

import pytest

from agent_bridge.errors import BridgeError
from agent_bridge.storage.sqlite import Storage


def test_productivity_persistence_and_scope(tmp_path):
    path = tmp_path / "db.sqlite"
    # Simulate an earlier database version without the new tables.
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version=4")
    st = Storage(path)
    try:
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
