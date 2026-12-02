"""Permission profiles, dangerous-flag checks, secret redaction, path audit and
worker-context (recursion) detection."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath

from ..config import PERMISSION_PROFILES
from ..errors import BridgeError

ENV_PARENT_TASK = "AGENT_BRIDGE_PARENT_TASK_ID"
ENV_DEPTH = "AGENT_BRIDGE_DEPTH"
ENV_SUPERVISOR = "AGENT_BRIDGE_SUPERVISOR"
ENV_PROJECT = "AGENT_BRIDGE_PROJECT"

PROFILE_DESCRIPTIONS: dict[str, str] = {
    "read_only": "Analysis and review. The worker must not modify files.",
    "workspace_write": "Code changes inside the task worktree.",
    "restricted_exec": "Code changes plus build/test commands allowed by the CLI's sandbox or allow-list.",
    "custom": "CLI arguments configured explicitly by the user in [agents.<id>.permission_args].",
}

# Flags that switch an agent CLI into "approve everything" or "no sandbox" mode.
DANGEROUS_ARG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^--dangerously[-_]", re.IGNORECASE),
    re.compile(r"^--yolo$", re.IGNORECASE),
    re.compile(r"^--trust-all-tools$", re.IGNORECASE),
    re.compile(r"danger-full-access", re.IGNORECASE),
    re.compile(r"always-proceed", re.IGNORECASE),
)


def validate_profile(profile: str) -> str:
    if profile not in PERMISSION_PROFILES:
        raise BridgeError(
            "invalid_permission_profile",
            f"unknown permission_profile {profile!r}; expected one of {list(PERMISSION_PROFILES)}",
        )
    return profile


def is_write_profile(profile: str) -> bool:
    return profile != "read_only"


def find_dangerous_args(args: Iterable[str]) -> list[str]:
    return [a for a in args if any(p.search(a) for p in DANGEROUS_ARG_PATTERNS)]


def ensure_no_dangerous_args(args: Iterable[str], allow: bool, where: str) -> None:
    bad = find_dangerous_args(args)
    if bad and not allow:
        raise BridgeError(
            "dangerous_flags_forbidden",
            f"{where} contains full-permission flags {bad}; set [security].allow_dangerous_flags = true "
            "only if you accept auto-approval of every tool call",
        )


# ---------------------------------------------------------------------------
# Secret redaction
# ---------------------------------------------------------------------------

_REDACTED = "[REDACTED]"
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{16,}"), _REDACTED),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"), _REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), _REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), _REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), _REDACTED),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"), _REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), _REDACTED),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/\-]{12,}=*"), r"\1 " + _REDACTED),
    (
        re.compile(
            r"(?i)\b([A-Z0-9_]*(?:API[_-]?KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIALS?)\b)"
            r"(\s*[=:]\s*)(\"[^\"]{4,}\"|'[^']{4,}'|[^\s\"',;]{4,})"
        ),
        r"\1\2" + _REDACTED,
    ),
    (
        re.compile(
            r"(?i)(\"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|token|secret|password|authorization)\"\s*:\s*)\"[^\"]{4,}\""
        ),
        r'\1"' + _REDACTED + '"',
    ),
)


def redact(text: str | None) -> str | None:
    if not text:
        return text
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_obj(value: object) -> object:
    """Recursively redact strings inside JSON-like structures."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_obj(v) for v in value]
    if isinstance(value, dict):
        return {k: redact_obj(v) for k, v in value.items()}
    return value


def truncate(text: str | None, limit: int) -> str | None:
    if text is None or len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"


# ---------------------------------------------------------------------------
# allowed_paths validation and audit
# ---------------------------------------------------------------------------


def normalize_rel_path(path: str) -> str:
    """Normalize a repository-relative path for comparison (forward slashes, case-folded)."""
    cleaned = path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.rstrip("/").casefold()


def validate_allowed_paths(paths: list[str]) -> list[str]:
    result: list[str] = []
    for raw in paths:
        p = raw.strip()
        if not p:
            continue
        if PureWindowsPath(p).is_absolute() or PureWindowsPath(p).drive or p.startswith(("/", "\\")):
            raise BridgeError("invalid_allowed_paths", f"allowed_paths must be repository-relative: {raw!r}")
        parts = PurePosixPath(p.replace("\\", "/")).parts
        if ".." in parts:
            raise BridgeError("invalid_allowed_paths", f"allowed_paths must not contain '..': {raw!r}")
        result.append(p.replace("\\", "/"))
    return result


def path_violations(changed_files: Iterable[str], allowed_paths: list[str]) -> list[str]:
    """Return changed files outside allowed_paths (empty allowed_paths = no restriction)."""
    if not allowed_paths:
        return []
    allowed = [normalize_rel_path(a) for a in allowed_paths]
    violations = []
    for changed in changed_files:
        norm = normalize_rel_path(changed)
        if not any(a in ("", ".") or norm == a or norm.startswith(a + "/") for a in allowed):
            violations.append(changed)
    return violations


def paths_overlap(a: list[str], b: list[str]) -> bool:
    """Conservative overlap test between two allowed_paths lists (empty = whole repo)."""
    if not a or not b:
        return True
    for x in map(normalize_rel_path, a):
        for y in map(normalize_rel_path, b):
            if x == y or x.startswith(y + "/") or y.startswith(x + "/") or "" in (x, y):
                return True
    return False


# ---------------------------------------------------------------------------
# Worker-context detection (recursion guard)
# ---------------------------------------------------------------------------


@dataclass
class WorkerContext:
    is_worker: bool = False
    reasons: list[str] = field(default_factory=list)
    parent_task_id: str | None = None
    depth: int = 0


def detect_worker_context(running_task_ids: Iterable[str]) -> WorkerContext:
    """Detect whether this bridge was (indirectly) launched by a worker we started.

    Two independent signals: the environment marker we set for every worker, and
    membership in a running task's named Job Object (inherited by all descendants,
    so it works even when the worker CLI scrubs environment variables)."""
    from ..processes.windows import current_process_in_named_job, job_name_for

    ctx = WorkerContext()
    parent = os.environ.get(ENV_PARENT_TASK)
    if parent:
        ctx.is_worker = True
        ctx.parent_task_id = parent
        ctx.reasons.append(f"environment variable {ENV_PARENT_TASK}={parent}")
    try:
        ctx.depth = int(os.environ.get(ENV_DEPTH, "0"))
    except ValueError:
        ctx.depth = 1
    for task_id in running_task_ids:
        if current_process_in_named_job(job_name_for(task_id)):
            ctx.is_worker = True
            ctx.parent_task_id = ctx.parent_task_id or task_id
            ctx.reasons.append(f"process belongs to the job object of running task {task_id}")
            break
    return ctx
