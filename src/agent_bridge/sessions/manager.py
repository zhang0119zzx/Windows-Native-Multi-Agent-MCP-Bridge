"""Session bookkeeping: decides whether a finished task can be continued with its agent session."""

from __future__ import annotations

from pathlib import Path

from ..adapters.base import BaseAgentAdapter, validate_session_id
from ..adapters.registry import AgentRegistry
from ..errors import BridgeError
from ..models import TaskRecord
from ..storage.sqlite import Storage


class SessionManager:
    def __init__(self, storage: Storage, registry: AgentRegistry) -> None:
        self.storage = storage
        self.registry = registry

    def get(self, task_id: str) -> TaskRecord:
        record = self.storage.get_task(task_id)
        if record is None:
            raise BridgeError("unknown_task", f"task {task_id!r} not found")
        return record

    def resume_target(self, task_id: str) -> tuple[TaskRecord, BaseAgentAdapter]:
        record = self.get(task_id)
        if not record.is_terminal:
            raise BridgeError(
                "task_active", f"task {task_id} is {record.status}; wait for it to finish before resuming"
            )
        adapter = self.registry.adapter_for_dispatch(record.agent)
        if not adapter.capabilities().session_resume:
            raise BridgeError("capability_not_supported", f"agent {record.agent!r} does not support session resume")
        if not record.session_id:
            raise BridgeError(
                "no_session", f"task {task_id} has no recorded agent session id (it may have failed before the agent started)"
            )
        validate_session_id(record.session_id)
        if not record.workspace or not Path(record.workspace).is_dir():
            raise BridgeError("workspace_error", f"workspace of task {task_id} no longer exists; use retry_task instead")
        return record, adapter
