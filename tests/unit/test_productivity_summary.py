from agent_bridge.productivity import policy_advice, productivity_summary
from agent_bridge.storage.sqlite import Storage


def test_summary_scope_coverage_and_failure_denominator(tmp_path):
    storage = Storage(tmp_path / "db.sqlite")
    try:
        def save(wid, supervisor, mode, result, elapsed, task_type="feature", attempts=None):
            attempts = attempts or []
            storage.record_workflow("C:/repo", supervisor, {
                "workflow_id": wid, "task_type": task_type, "complexity": "medium",
                "mode": mode, "result": result, "elapsed_seconds": elapsed,
                "task_ids": [a["task_id"] for a in attempts], "attempts": attempts,
                "supervisor_usage": [{"unit": "credits", "meter": "monthly", "value": 2}] if wid == "a" else None,
            })
        save("a", "sup", "mixed", "accepted", 10, attempts=[
            {"task_id": "w1", "agent": "worker", "status": "succeeded", "run_seconds": 4, "usage": {"credits": 1}},
            {"task_id": "w2", "agent": "worker", "status": "failed", "kind": "retry"},
        ])
        save("b", "sup", "mixed", "abandoned", 20)
        save("c", "sup", "solo", "accepted", None)
        save("d", "other", "solo", "accepted", 1)
        save("e", "sup", "solo", "accepted", 3, task_type="other")
        storage.record_acceptance("w1", "sup", "accepted", "tested")
        storage.record_acceptance("w2", "other", "rejected", "different reviewer")
        data = productivity_summary(storage, "C:/repo", "sup", task_type="feature")
        assert data["total_reports"] == 4 and data["matched_reports"] == 3
        groups = {g["mode"]: g for g in data["workflow_groups"]}
        assert groups["mixed"]["samples"] == 2 and groups["mixed"]["abandoned"] == 1
        assert groups["mixed"]["accepted_per_hour"] == 120
        assert groups["mixed"]["supervisor_native_metrics"] == [
            {"unit": "credits", "meter": "monthly", "known": 1, "median": 2}
        ]
        assert groups["solo"]["accepted_per_hour"] is None
        worker = data["worker_groups"][0]
        assert worker["attempts"] == 2 and worker["reviewed"] == worker["accepted"] == 1
        assert worker["usage_known"] == 1 and worker["run"]["known"] == 1
        assert productivity_summary(storage, "C:/repo", "sup", limit=1)["sampled_reports"] == 1
        assert productivity_summary(storage, "C:/other", "sup")["matched_reports"] == 0
        assert productivity_summary(storage, "C:/repo", None)["matched_reports"] == 0
        assert policy_advice("solo")["enforcement"] == "advisory_only"
    finally:
        storage.close()
