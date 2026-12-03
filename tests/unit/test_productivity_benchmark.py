import importlib.util
import sqlite3
from pathlib import Path

import pytest


def load_benchmark():
    path = Path(__file__).resolve().parents[2] / "benchmarks" / "productivity.py"
    spec = importlib.util.spec_from_file_location("productivity_benchmark", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_prepare_and_solo_roundtrip(tmp_path):
    bench = load_benchmark()
    root = tmp_path / "experiment"
    manifest = bench.prepare(root, "codex", "test-model", "medium", 1, 42)
    assert len(manifest["runs"]) == 9
    for case in bench.CASES:
        assert len({r["base_commit"] for r in manifest["runs"] if r["case"] == case}) == 1
    run = next(r for r in manifest["runs"] if r["case"] == "small-bug" and r["arm"] == "solo")
    directory = root / run["id"]
    repo = directory / "repo"
    db = directory / "bridge-data" / "agent_bridge.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE tasks (task_id, repository, agent, model, reasoning_effort, kind, parent_task_id, status, failure_kind, usage, created_at, started_at, finished_at)")
    bench.start(root, manifest, run)
    assert not bench.check(root, manifest, run)["passed"]
    (repo / "limits.py").write_text("def clamp(value, low, high):\n    if low > high: raise ValueError()\n    return max(low, min(high, value))\n", encoding="utf-8")
    finished = bench.finish(root, manifest, run, False, None, 0)
    assert finished["result"] == "accepted" and finished["first_observed_check_passed"] is False
    assert finished["attempts"] == [] and finished["policy_compliant"]
    report = bench.summarize(manifest)
    assert report["groups"]["small-bug"]["solo"]["accepted"] == 1
    assert report["groups"]["small-bug"]["solo"]["supervisor_usage_known_runs"] == 0
    assert not any(p["eligible"] for p in report["paired_comparisons"])
    with pytest.raises(ValueError):
        bench.start(root, manifest, run)


def test_report_keeps_failed_and_noncompliant_runs():
    bench = load_benchmark()
    def run(arm, result, seconds, compliant):
        return dict(case="small-bug", repeat=1, arm=arm, state="finished", result=result,
                    elapsed_seconds=seconds, attempts=[], policy_compliant=compliant,
                    supervisor_usage=None, first_observed_check_passed=None)
    manifest = {"repeats": 1, "runs": [run("solo", "accepted", 10, True),
                                      run("eager", "abandoned", 20, False),
                                      run("adaptive", "accepted", 8, True)]}
    # Other cases remain planned, so unfinished coverage stays explicit.
    manifest["runs"] += [
        dict(case=case, repeat=1, arm=arm, state="planned")
        for case in bench.CASES if case != "small-bug" for arm in bench.ARMS
    ]
    manifest["runs"][0]["supervisor_usage"] = [{"unit": "input_tokens", "value": 100}]
    manifest["runs"][2]["supervisor_usage"] = [{"unit": "input_tokens", "value": 70},
                                                {"unit": "credits", "value": 2}]
    summary = bench.summarize(manifest)
    eager = summary["groups"]["small-bug"]["eager"]
    assert eager["abandoned"] == 1 and eager["acceptance_rate_finished"] == 0
    assert eager["policy_violations"] == 1 and eager["total_finished_seconds"] == 20
    pairs = [p for p in summary["paired_comparisons"] if p["case"] == "small-bug"]
    assert pairs[0]["seconds_saved"] is None
    assert pairs[1]["seconds_saved"] == 2
    assert pairs[1]["supervisor_native_metric_deltas"] == [{"unit": "input_tokens", "meter": None, "saved": 30}]
    assert pairs[0]["supervisor_native_metric_deltas"] == []
    assert summary["groups"]["coupled"]["solo"]["finished"] == 0
    assert summary["groups"]["small-bug"]["eager"]["supervisor_native_metrics"] == []
