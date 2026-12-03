"""Bounded descriptive telemetry; no model calls, rankings or scheduling side effects."""
from __future__ import annotations

import math
from collections import defaultdict
from statistics import median
from typing import Any

from .storage.sqlite import Storage

_POLICIES = {
    "adaptive": "Default to direct execution. Delegate only independently verifiable work with a clear net benefit.",
    "solo": "Prefer completing the work yourself; do not delegate unless the user specifically requires it.",
    "economy": "Prioritize conserving scarce quota and actual cost; account for handoff and review. Use the least costly suitable worker/model.",
    "speed": "Prioritize end-to-end critical-path savings, not worker runtime or maximum concurrency.",
    "quality": "Prioritize original acceptance criteria and independent checks when risks justify them; avoid redundant review.",
}


def policy_advice(mode: str) -> dict[str, str]:
    return {"mode": mode, "guidance": _POLICIES[mode], "enforcement": "advisory_only"}


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _metric(values: list[Any]) -> dict[str, Any]:
    known = [v for v in values if _number(v)]
    return {"known": len(known), "median": median(known) if known else None}


def _native_metrics(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[tuple[str, str | None], list[float]] = defaultdict(list)
    for row in rows:
        # Do not count a duplicated meter twice, or treat unknown as zero.
        per_run: dict[tuple[str, str | None], list[float]] = defaultdict(list)
        for metric in row.get("supervisor_usage") or []:
            if _number(metric.get("value")):
                per_run[(metric["unit"], metric.get("meter"))].append(metric["value"])
        for key, values in per_run.items():
            if len(values) == 1:
                buckets[key].append(values[0])
    return [{"unit": unit, "meter": meter, "known": len(values), "median": median(values)}
            for (unit, meter), values in sorted(buckets.items(), key=lambda item: (item[0][0], item[0][1] or ""))][:20]


def _workflow_group(key: tuple, rows: list[dict]) -> dict[str, Any]:
    task_type, complexity, mode, model, effort = key
    accepted = [r for r in rows if r.get("result") == "accepted"]
    times = [r.get("elapsed_seconds") for r in rows]
    timed = [v for v in times if _number(v)]
    first = [r.get("first_pass_accepted") for r in rows if type(r.get("first_pass_accepted")) is bool]
    return {
        "task_type": task_type, "complexity": complexity, "mode": mode,
        "supervisor_model": model, "supervisor_effort": effort, "samples": len(rows),
        "accepted": len(accepted), "rejected": sum(r.get("result") == "rejected" for r in rows),
        "abandoned": sum(r.get("result") == "abandoned" for r in rows),
        "first_pass_known": len(first), "first_pass_accepted": sum(first),
        "elapsed": _metric(times), "accepted_elapsed": _metric([r.get("elapsed_seconds") for r in accepted]),
        # Throughput is valid only if all finished reports have usable durations.
        "accepted_per_hour": len(accepted) * 3600 / sum(timed) if len(timed) == len(rows) and sum(timed) > 0 else None,
        "rework": _metric([r.get("rework_count") for r in rows]),
        "human_interventions": _metric([r.get("human_interventions") for r in rows]),
        "supervisor_usage_known": sum(bool(r.get("supervisor_usage")) for r in rows),
        "supervisor_native_metrics": _native_metrics(rows),
        "latest_report": max(r["recorded_at"] for r in rows),
    }


def _worker_group(key: tuple, rows: list[dict], verdicts: dict[str, str]) -> dict[str, Any]:
    task_type, complexity, agent, model, effort = key
    decisions = [verdicts.get(r["task_id"]) for r in rows]
    return {
        "task_type": task_type, "complexity": complexity, "agent": agent,
        "model_override": model, "effort_override": effort, "attempts": len(rows),
        "execution_succeeded": sum(r.get("status") == "succeeded" for r in rows),
        "reviewed": sum(v in ("accepted", "rejected") for v in decisions),
        "accepted": decisions.count("accepted"), "rejected": decisions.count("rejected"),
        "resume_or_retry": sum(r.get("kind") in ("resume", "retry") for r in rows),
        "queue": _metric([r.get("queue_seconds") for r in rows]),
        "run": _metric([r.get("run_seconds") for r in rows]),
        "usage_known": sum(bool(r.get("usage")) for r in rows),
    }


def productivity_summary(storage: Storage, repository: str, supervisor: str | None, *,
                         task_type: str | None = None, limit: int = 100) -> dict[str, Any]:
    """Filter after selecting the newest bounded sample. Never scan the full DB or mix supervisors."""
    limit = min(max(limit, 1), 200)
    if supervisor:
        rows, total = storage.list_workflows(repository, supervisor, limit, 0)
    else:
        rows, total = [], 0
    selected = [r for r in rows if task_type is None or r.get("task_type") == task_type]
    verdicts = storage.workflow_acceptances([r["workflow_id"] for r in selected], supervisor) if supervisor else {}
    workflows: dict[tuple, list[dict]] = defaultdict(list)
    workers: dict[tuple, list[dict]] = defaultdict(list)
    for row in selected:
        kind = row.get("task_type", "unknown")
        complexity = row.get("complexity", "unknown")
        workflows[(kind, complexity, row.get("mode"), row.get("supervisor_model"),
                   row.get("supervisor_reasoning_effort"))].append(row)
        for attempt in row.get("attempts", []):
            workers[(kind, complexity, attempt["agent"], attempt.get("model"),
                     attempt.get("reasoning_effort"))].append(attempt)
    # Presentation order is sample count, not a performance ranking.
    workflow_groups = sorted((_workflow_group(k, v) for k, v in workflows.items()),
                             key=lambda g: -g["samples"])
    worker_groups = sorted((_worker_group(k, v, verdicts) for k, v in workers.items()),
                           key=lambda g: -g["attempts"])
    return {
        "total_reports": total, "sampled_reports": len(rows), "matched_reports": len(selected),
        "sample_limit": limit, "task_type_filter": task_type,
        "oldest_sample": rows[-1]["recorded_at"] if rows else None,
        "newest_sample": rows[0]["recorded_at"] if rows else None,
        "workflow_groups": workflow_groups[:30], "worker_groups": worker_groups[:30],
        "workflow_group_count": len(workflow_groups), "worker_group_count": len(worker_groups),
        "note": "Reported observational samples only, not causal evidence or agent rankings. Filters apply after "
                "the latest sample is selected. Missing metrics are unknown. Worker task type/complexity refer to the "
                "whole workflow, not individual subtasks. Worker model/effort are recorded "
                "overrides; null means CLI/config default, not a known model. Raw native worker usage stays "
                "in list_workflow_results; units are never combined. No automatic dispatch decisions.",
    }
