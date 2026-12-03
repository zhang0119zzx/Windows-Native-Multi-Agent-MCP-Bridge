"""Opt-in, local productivity benchmark. No model calls, no automatic agent launch."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sqlite3
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ARMS = ("solo", "eager", "adaptive")
POLICIES = {
    "solo": "Complete the entire task yourself. Do not dispatch, resume or retry any Worker.",
    "eager": "Actively delegate independent work to suitable Workers where feasible; use at least one Worker. Do not fabricate tasks or duplicate implementations. Integrate their changes yourself.",
    "adaptive": "Follow AGENTS.md: direct execution is the default; delegate only for clear net benefit. Zero Workers is valid.",
}
CASES = {
    "small-bug": {
        "prompt": "Fix clamp(value, low, high) in limits.py. It must return the value bounded inclusively by low and high, raise ValueError when low > high, and not mutate anything. Only modify limits.py.",
        "files": {"limits.py": "def clamp(value, low, high):\n    return min(low, max(high, value))\n"},
        "allowed": ["limits.py"],
    },
    "independent": {
        "prompt": "Implement two independent modules: stats.py must expose count_open(items), counting dicts whose done value is False; formatters.py must expose format_item(item), returning '[x] ' or '[ ] ' followed by the title according to done. Only modify those two files; implement and integrate both.",
        "files": {"stats.py": "def count_open(items):\n    raise NotImplementedError\n", "formatters.py": "def format_item(item):\n    raise NotImplementedError\n"},
        "allowed": ["stats.py", "formatters.py"],
    },
    "coupled": {
        "prompt": "Extend this inventory: stock.py exposes reserve(stock, sku, quantity), returning a new stock dictionary with quantity deducted, raising ValueError for non-positive quantity, missing SKU, or insufficient stock. orders.py exposes place_order(stock, lines), where lines is a list of (sku, quantity) pairs: reserve all lines atomically, return updated stock, preserve original input even on failure. Empty orders return an equal but distinct dict. Only modify stock.py and orders.py.",
        "files": {"stock.py": "def reserve(stock, sku, quantity):\n    raise NotImplementedError\n", "orders.py": "from stock import reserve\n\n\ndef place_order(stock, lines):\n    raise NotImplementedError\n"},
        "allowed": ["stock.py", "orders.py"],
    },
}


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-c", "core.hooksPath=" + str(repo / ".git" / "disabled-hooks"),
                                    "-c", "user.name=AgentBridge Benchmark", "-c", "user.email=benchmark@example.invalid",
                                    *args], cwd=repo, text=True, encoding="utf-8").strip()


def write_json(path: Path, value: object) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(path)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def prepare(root: Path, supervisor: str, model: str, effort: str, repeats: int, seed: int) -> dict:
    if not 1 <= repeats <= 20:
        raise ValueError("repeats must be 1..20")
    root.mkdir(parents=True, exist_ok=False)
    rules = (Path(__file__).resolve().parents[1] / "AGENTS.md").read_text(encoding="utf-8")
    order = [(case, repeat, arm) for case in CASES for repeat in range(1, repeats + 1) for arm in ARMS]
    random.Random(seed).shuffle(order)
    baselines = {}
    for case, spec in CASES.items():
        base = root / ("base-" + case)
        base.mkdir()
        git(base, "init", "-q", "-b", "main")
        for name, content in spec["files"].items():
            (base / name).write_text(content, encoding="utf-8")
        (base / "AGENTS.md").write_text(rules, encoding="utf-8")
        (base / ".gitignore").write_text("/.codex/\n/.kiro/\n/.agents/\n/__pycache__/\n", encoding="utf-8")
        git(base, "add", "-A")
        git(base, "commit", "-q", "-m", "Benchmark baseline")
        baselines[case] = (base, git(base, "rev-parse", "HEAD"))
    runs = []
    for index, (case, repeat, arm) in enumerate(order, 1):
        run_id = f"{index:03d}-{case}-{repeat}-{arm}"
        directory = root / run_id
        directory.mkdir()
        repo = directory / "repo"
        subprocess.run(["git", "clone", "-q", "--no-local", str(baselines[case][0]), str(repo)], check=True)
        # No remote push target; no changes to the user's existing repositories.
        git(repo, "remote", "remove", "origin")
        (directory / "bridge-data").mkdir()
        prompt = CASES[case]["prompt"] + "\n\n" + POLICIES[arm] + (
            "\nUse this repository only. Do not push or modify configuration, AGENTS.md or verifier. "
            "Deliver the integrated implementation in this checkout; do not leave results only in worker worktrees. "
            "Stop and report when ready for independent acceptance."
        )
        (directory / "prompt.txt").write_text(prompt, encoding="utf-8")
        runs.append({"id": run_id, "case": case, "repeat": repeat, "arm": arm,
                     "base_commit": baselines[case][1], "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                     "state": "planned", "checks": []})
    manifest = {"version": 1, "supervisor": supervisor, "model": model, "effort": effort,
                "seed": seed, "repeats": repeats, "runs": runs}
    write_json(root / "manifest.json", manifest)
    return manifest


def worker_attempts(root: Path, run: dict) -> list[dict] | None:
    directory = root / run["id"]
    db = directory / "bridge-data" / "agent_bridge.sqlite"
    if not db.is_file():
        return None
    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT task_id, repository, agent, model, reasoning_effort, kind, parent_task_id, "
                            "status, failure_kind, usage, created_at, started_at, finished_at FROM tasks "
                            "ORDER BY created_at, task_id").fetchall()
    attempts = []
    for row in rows:
        item = dict(row)
        if Path(item.pop("repository")).resolve() != (directory / "repo").resolve():
            raise ValueError("benchmark data directory contains tasks from another repository")
        item["usage"] = json.loads(item["usage"]) if item["usage"] is not None else None
        attempts.append(item)
    return attempts


def start(root: Path, manifest: dict, run: dict) -> None:
    if run["state"] != "planned":
        raise ValueError("run must be planned; never reuse a session")
    if any(x["state"] == "running" for x in manifest["runs"]):
        raise ValueError("finish the running trial before starting another")
    repo = root / run["id"] / "repo"
    if git(repo, "rev-parse", "HEAD") != run["base_commit"] or git(repo, "status", "--porcelain"):
        raise ValueError("benchmark checkout is not at the clean baseline")
    attempts = worker_attempts(root, run)
    if attempts is None or attempts:
        raise ValueError("initialize the isolated MCP database before start; it must contain zero attempts")
    prompt_path = root / run["id"] / "prompt.txt"
    if hashlib.sha256(prompt_path.read_text(encoding="utf-8").encode()).hexdigest() != run["prompt_sha256"]:
        raise ValueError("prompt changed")
    run["state"] = "running"
    run["started_epoch"] = time.time()
    write_json(root / "manifest.json", manifest)
    print(prompt_path.read_text(encoding="utf-8"))


def verify(repo: Path, case: str, base: str) -> dict:
    # Verify integrated output, not the supervisor's claims or its own tests.
    tracked = git(repo, "diff", "--name-only", base, "--").splitlines()
    untracked = git(repo, "ls-files", "--others", "--exclude-standard").splitlines()
    unexpected = sorted(set(tracked + untracked) - set(CASES[case]["allowed"]))
    if unexpected:
        return {"passed": False, "reason": "unexpected changed paths", "paths": unexpected}
    for name in CASES[case]["allowed"]:
        path = repo / name
        if not path.is_file() or path.is_symlink() or path.resolve().parent != repo.resolve():
            return {"passed": False, "reason": "missing or redirected source", "path": name}
    # Explicit opt-in required at the CLI: this executes AI-generated Python with local user privileges.
    try:
        proc = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("verify_productivity.py")), case, str(repo)],
                              cwd=repo, capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        return {"passed": False, "reason": "verifier timeout"}
    return {"passed": proc.returncode == 0, "reason": "independent verifier", "exit_code": proc.returncode}


def check(root: Path, manifest: dict, run: dict) -> dict:
    if run["state"] != "running":
        raise ValueError("start run first")
    result = verify(root / run["id"] / "repo", run["case"], run["base_commit"])
    run["checks"].append(result)
    write_json(root / "manifest.json", manifest)
    return result


def finish(root: Path, manifest: dict, run: dict, abandoned: bool, usage: list | None, interventions: int | None) -> dict:
    if run["state"] != "running":
        raise ValueError("start run first")
    attempts = worker_attempts(root, run)
    if attempts is None:
        raise ValueError("isolated database is missing; do not assume zero worker usage")
    if any(a["status"] in ("queued", "starting", "running") for a in attempts):
        raise ValueError("stop or finish all workers before recording final result")
    result = None if abandoned else check(root, manifest, run)
    elapsed = time.time() - run["started_epoch"]
    if elapsed < 0:
        raise ValueError("system clock moved backward")
    compliant = not (run["arm"] == "solo" and attempts) and not (run["arm"] == "eager" and not attempts)
    run.update(state="finished", result="abandoned" if abandoned else "accepted" if result["passed"] else "rejected",
               elapsed_seconds=round(elapsed, 3), attempts=attempts, policy_compliant=compliant,
               first_observed_check_passed=run["checks"][0]["passed"] if run["checks"] else None,
               supervisor_usage=usage, human_interventions=interventions)
    write_json(root / "manifest.json", manifest)
    return run


def metric_map(run: dict) -> dict[tuple[str, str | None], float]:
    return {(m["unit"], m.get("meter")): m["value"] for m in (run.get("supervisor_usage") or [])}


def summarize_usage(runs: list[dict]) -> list[dict]:
    metrics = {}
    for run in runs:
        for key, value in metric_map(run).items():
            metrics.setdefault(key, []).append(value)
    return [{"unit": unit, "meter": meter, "known_runs": len(values), "finished_runs": len(runs),
             "median": statistics.median(values), "observed_sum": sum(values),
             "complete": len(values) == len(runs)}
            for (unit, meter), values in sorted(metrics.items(), key=lambda x: (x[0][0], x[0][1] or ""))]


def observed_overlap(attempts: list[dict]) -> bool | None:
    """Whether recorded Worker execution intervals overlap, not whether useful work overlapped."""
    intervals = []
    incomplete = False
    for attempt in attempts:
        if attempt.get("started_at") and attempt.get("finished_at"):
            intervals.append((datetime.fromisoformat(attempt["started_at"]),
                              datetime.fromisoformat(attempt["finished_at"])))
        else:
            incomplete = True
    if any(max(a[0], b[0]) < min(a[1], b[1])
           for index, a in enumerate(intervals) for b in intervals[index + 1:]):
        return True
    return None if incomplete and len(attempts) > 1 else False


def summarize(manifest: dict) -> dict:
    runs = manifest["runs"]
    groups = {}
    for case in CASES:
        groups[case] = {}
        for arm in ARMS:
            planned = [r for r in runs if r["case"] == case and r["arm"] == arm]
            finished = [r for r in planned if r["state"] == "finished"]
            accepted = [r for r in finished if r["result"] == "accepted"]
            compliant = [r for r in finished if r["policy_compliant"]]
            groups[case][arm] = {
                "planned": len(planned), "finished": len(finished), "accepted": len(accepted),
                "rejected": sum(r["result"] == "rejected" for r in finished),
                "abandoned": sum(r["result"] == "abandoned" for r in finished),
                "policy_violations": len(finished) - len(compliant),
                "acceptance_rate_finished": len(accepted) / len(finished) if finished else None,
                "median_accepted_seconds": statistics.median(r["elapsed_seconds"] for r in accepted) if accepted else None,
                "total_finished_seconds": sum(r["elapsed_seconds"] for r in finished) if finished else None,
                "accepted_per_hour": (len(accepted) * 3600 / sum(r["elapsed_seconds"] for r in finished)
                                      if finished and sum(r["elapsed_seconds"] for r in finished) > 0 else None),
                "supervisor_usage_known_runs": sum(r["supervisor_usage"] is not None for r in finished),
                "supervisor_native_metrics": summarize_usage(finished),
                "runs_with_observed_worker_overlap": sum(observed_overlap(r["attempts"]) is True for r in finished),
                "worker_attempts": sum(len(r["attempts"]) for r in finished),
                "worker_usage_known_attempts": sum(a["usage"] is not None for r in finished for a in r["attempts"]),
                "first_check_known": sum(r["first_observed_check_passed"] is not None for r in finished),
                "first_check_passed": sum(r["first_observed_check_passed"] is True for r in finished),
            }
    pairs = []
    for case in CASES:
        for repeat in range(1, manifest["repeats"] + 1):
            block = {r["arm"]: r for r in runs if r["case"] == case and r["repeat"] == repeat}
            solo = block["solo"]
            for arm in ("eager", "adaptive"):
                other = block[arm]
                valid = all(r["state"] == "finished" and r["result"] == "accepted" and r["policy_compliant"]
                            for r in (solo, other))
                left, right = metric_map(solo), metric_map(other)
                usage_deltas = [{"unit": unit, "meter": meter, "saved": left[(unit, meter)] - right[(unit, meter)]}
                                for unit, meter in sorted(left.keys() & right.keys(), key=lambda k: (k[0], k[1] or ""))]
                pairs.append({"case": case, "repeat": repeat, "comparison": arm + "_vs_solo",
                              "eligible": valid,
                              "seconds_saved": solo["elapsed_seconds"] - other["elapsed_seconds"] if valid else None,
                              "supervisor_native_metric_deltas": usage_deltas if valid else []})
    return {"groups": groups, "paired_comparisons": pairs,
            "note": "All finished runs, including failures and policy violations, count in group outcomes. "
                    "Paired time differences require both accepted and compliant. Missing usage is unknown; "
                    "inspect native per-run metrics in manifest.json. Small samples are descriptive, not proof of superiority."}


def read_usage(path: Path | None) -> list | None:
    if path is None:
        return None
    data = read_json(path)
    if not isinstance(data, list) or not data:
        raise ValueError("usage file must contain a nonempty list of native metrics")
    seen = set()
    for metric in data:
        if not isinstance(metric, dict) or set(metric) - {"unit", "value", "meter"}:
            raise ValueError("invalid usage metric")
        unit, value, meter = metric.get("unit"), metric.get("value"), metric.get("meter")
        if unit not in ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens",
                        "total_tokens", "credits", "usd", "quota_percentage_points"):
            raise ValueError("unknown usage unit")
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError("usage must be a finite nonnegative number")
        if meter is not None and (not isinstance(meter, str) or len(meter) > 100):
            raise ValueError("invalid meter")
        if (unit, meter) in seen:
            raise ValueError("duplicate usage metric")
        seen.add((unit, meter))
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("root", type=Path)
    p.add_argument("--supervisor", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--effort", required=True)
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--seed", type=int, default=42)
    for command in ("start", "check", "finish", "report"):
        p = sub.add_parser(command)
        p.add_argument("root", type=Path)
        if command != "report":
            p.add_argument("run_id")
        if command in ("check", "finish"):
            p.add_argument("--allow-exec", action="store_true", help="run generated Python locally (NOT sandboxed)")
        if command == "finish":
            p.add_argument("--abandoned", action="store_true")
            p.add_argument("--usage", type=Path)
            p.add_argument("--human-interventions", type=int)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.command == "prepare":
        manifest = prepare(root, args.supervisor, args.model, args.effort, args.repeats, args.seed)
        print("\n".join(r["id"] for r in manifest["runs"]))
        return
    manifest = read_json(root / "manifest.json")
    if args.command == "report":
        output = summarize(manifest)
        write_json(root / "report.json", output)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return
    run = next((r for r in manifest["runs"] if r["id"] == args.run_id), None)
    if run is None:
        parser.error("unknown run id")
    if args.command == "start":
        start(root, manifest, run)
        return
    if not args.allow_exec and not (args.command == "finish" and args.abandoned):
        parser.error("independent verifier executes generated code; review it and explicitly pass --allow-exec")
    if args.command == "check":
        result = check(root, manifest, run)
    else:
        if args.human_interventions is not None and args.human_interventions < 0:
            parser.error("human interventions must be nonnegative")
        result = finish(root, manifest, run, args.abandoned, read_usage(args.usage), args.human_interventions)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
