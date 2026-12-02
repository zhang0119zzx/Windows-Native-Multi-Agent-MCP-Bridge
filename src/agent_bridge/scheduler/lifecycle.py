"""Task state machine: the single source of truth for legal status transitions."""

from __future__ import annotations

from ..errors import BridgeError
from ..models import TaskStatus

S = TaskStatus

TERMINAL_STATES: frozenset[TaskStatus] = frozenset(
    {S.SUCCEEDED, S.FAILED, S.TIMED_OUT, S.CANCELLED, S.INTERRUPTED}
)
ACTIVE_STATES: frozenset[TaskStatus] = frozenset({S.QUEUED, S.STARTING, S.RUNNING})

TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    S.QUEUED: frozenset({S.STARTING, S.CANCELLED, S.FAILED, S.INTERRUPTED}),
    S.STARTING: frozenset({S.RUNNING, S.FAILED, S.TIMED_OUT, S.CANCELLED, S.INTERRUPTED}),
    S.RUNNING: frozenset({S.SUCCEEDED, S.FAILED, S.TIMED_OUT, S.CANCELLED, S.INTERRUPTED}),
}
for _terminal in TERMINAL_STATES:
    TRANSITIONS[_terminal] = frozenset()


def can_transition(current: TaskStatus, target: TaskStatus) -> bool:
    return target in TRANSITIONS[TaskStatus(current)]


def predecessors(target: TaskStatus) -> frozenset[TaskStatus]:
    """States from which ``target`` may be reached (used for compare-and-set updates)."""
    return frozenset(src for src, targets in TRANSITIONS.items() if target in targets)


def ensure_transition(current: TaskStatus, target: TaskStatus) -> None:
    if not can_transition(current, target):
        raise BridgeError(
            "invalid_transition", f"illegal task status transition {current} -> {target}"
        )


def is_terminal(status: TaskStatus | str) -> bool:
    return TaskStatus(status) in TERMINAL_STATES
