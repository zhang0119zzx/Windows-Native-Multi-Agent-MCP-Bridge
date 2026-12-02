"""Unified event recording: sanitized events in SQLite, sanitized raw stdout/stderr in files."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TextIO

from ..models import AgentEvent
from ..security.permissions import redact, redact_obj
from ..storage.sqlite import Storage

log = logging.getLogger(__name__)

EVENT_TYPES = (
    "task.created",
    "task.started",
    "task.completed",
    "task.failed",
    "task.timed_out",
    "task.cancelled",
    "task.interrupted",
    "agent.session",
    "agent.message",
    "agent.tool_call",
    "agent.tool_result",
    "agent.permission_required",
    "agent.warning",
    "agent.error",
    "agent.usage",
)

MAX_PAYLOAD_STRING = 4000
MAX_RAW_LOG_BYTES = 64 * 1024 * 1024


def _clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_PAYLOAD_STRING:
        return value[:MAX_PAYLOAD_STRING] + f"...[{len(value) - MAX_PAYLOAD_STRING} more chars]"
    if isinstance(value, list):
        return [_clip(v) for v in value[:200]]
    if isinstance(value, dict):
        return {k: _clip(v) for k, v in list(value.items())[:100]}
    return value


def task_log_dir(logs_root: Path, task_id: str) -> Path:
    return logs_root / "tasks" / task_id


class TaskEventRecorder:
    """EventSink for a single worker run."""

    def __init__(
        self,
        storage: Storage,
        logs_root: Path,
        task_id: str,
        agent: str,
        *,
        on_session: Callable[[str], Awaitable[None]] | None = None,
        on_process_started: Callable[[int, float | None], Awaitable[None]] | None = None,
    ) -> None:
        self.storage = storage
        self.task_id = task_id
        self.agent = agent
        self._on_session = on_session
        self._on_process_started = on_process_started
        self._dir = task_log_dir(logs_root, task_id)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._files: dict[str, TextIO] = {}
        self._sizes: dict[str, int] = {}
        self.session_id: str | None = None

    async def emit(self, event: AgentEvent) -> None:
        payload = redact_obj(_clip(event.payload))
        assert isinstance(payload, dict)
        self.storage.add_event(self.task_id, self.agent, event.event_type, payload)

    async def raw(self, stream: str, line: str) -> None:
        size = self._sizes.get(stream, 0)
        if size > MAX_RAW_LOG_BYTES:
            return
        fh = self._files.get(stream)
        if fh is None:
            fh = open(self._dir / f"{stream}.log", "a", encoding="utf-8", newline="\n")  # noqa: SIM115
            self._files[stream] = fh
        text = (redact(line) or "") + "\n"
        fh.write(text)
        self._sizes[stream] = size + len(text)
        if self._sizes[stream] > MAX_RAW_LOG_BYTES:
            fh.write("...[raw log truncated by AgentBridge]\n")

    async def session(self, session_id: str) -> None:
        if session_id and session_id != self.session_id:
            self.session_id = session_id
            await self.emit(AgentEvent(event_type="agent.session", payload={"session_id": session_id}))
            if self._on_session:
                await self._on_session(session_id)

    async def process_started(self, pid: int, create_time: float | None) -> None:
        if self._on_process_started:
            await self._on_process_started(pid, create_time)

    def close(self) -> None:
        for fh in self._files.values():
            try:
                fh.close()
            except OSError:
                pass
        self._files.clear()


def read_raw_log(logs_root: Path, task_id: str, stream: str, offset: int, limit: int) -> tuple[list[str], int]:
    path = task_log_dir(logs_root, task_id) / f"{stream}.log"
    if not path.is_file():
        return [], 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()
    return lines[offset : offset + limit], len(lines)
