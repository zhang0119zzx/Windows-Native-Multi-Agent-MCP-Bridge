"""SQLite persistence (WAL mode, safe for several bridge instances sharing one data dir)."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..models import TaskRecord, TaskStatus, iso, utcnow
from ..scheduler.lifecycle import ACTIVE_STATES, predecessors

SCHEMA_VERSION = 5

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    agent TEXT NOT NULL,
    title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL,
    permission_profile TEXT NOT NULL,
    workspace_mode TEXT NOT NULL,
    repository TEXT NOT NULL,
    base_ref TEXT NOT NULL,
    base_commit TEXT,
    workspace TEXT,
    branch TEXT,
    workspace_created INTEGER NOT NULL DEFAULT 0,
    workspace_owner TEXT,
    allowed_paths TEXT NOT NULL DEFAULT '[]',
    acceptance_criteria TEXT NOT NULL DEFAULT '[]',
    timeout_seconds INTEGER NOT NULL,
    model TEXT,
    reasoning_effort TEXT,
    context_window INTEGER,
    session_id TEXT,
    pid INTEGER,
    pid_created REAL,
    owner_instance TEXT,
    parent_task_id TEXT,
    kind TEXT NOT NULL DEFAULT 'new',
    attempt INTEGER NOT NULL DEFAULT 1,
    exit_code INTEGER,
    agent_status TEXT,
    agent_reported TEXT,
    summary TEXT,
    error TEXT,
    failure_kind TEXT,
    warnings TEXT NOT NULL DEFAULT '[]',
    changed_files TEXT NOT NULL DEFAULT '[]',
    usage TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_agent ON tasks(agent);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    agent TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, id);

CREATE TABLE IF NOT EXISTS instances (
    instance_id TEXT PRIMARY KEY,
    pid INTEGER NOT NULL,
    pid_created REAL,
    supervisor TEXT,
    started_at TEXT NOT NULL,
    project TEXT,
    config_path TEXT,
    config_digest TEXT
);

-- Additive v5 tables: no changes to old task rows or lifecycle state.
CREATE TABLE IF NOT EXISTS task_acceptance (
    task_id TEXT PRIMARY KEY,
    supervisor TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('accepted', 'rejected')),
    evidence TEXT NOT NULL,
    reported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_reports (
    workflow_id TEXT PRIMARY KEY,
    repository TEXT NOT NULL COLLATE NOCASE,
    supervisor TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workflow_scope ON workflow_reports(repository, supervisor, recorded_at);
CREATE TABLE IF NOT EXISTS workflow_tasks (
    task_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL
);
"""

_INSTANCE_COLUMNS_V3 = ("project", "config_path", "config_digest")
#: columns added in v4: the worker's reasoning effort and context window (audit + resume/retry)
_TASK_COLUMNS_V4 = (("reasoning_effort", "TEXT"), ("context_window", "INTEGER"))

_JSON_LIST_FIELDS = ("allowed_paths", "acceptance_criteria", "warnings", "changed_files")
_JSON_OBJ_FIELDS = ("usage",)


class Storage:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=10)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._migrate()
            self._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def _migrate(self) -> None:
        """Add columns introduced after a database was created (v1 -> v2 -> v3 -> v4)."""
        legacy = [("tasks", col, "TEXT") for col in ("agent_status", "agent_reported")]
        legacy += [("instances", col, "TEXT") for col in _INSTANCE_COLUMNS_V3]
        legacy += [("tasks", col, kind) for col, kind in _TASK_COLUMNS_V4]
        for table, column, kind in legacy:
            existing = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            if column in existing:
                continue
            try:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            except sqlite3.OperationalError as exc:
                # another bridge process sharing the data dir migrated at the same moment
                if "duplicate column" not in str(exc).lower():
                    raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _encode(fields: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in fields.items():
            if key in _JSON_LIST_FIELDS or key in _JSON_OBJ_FIELDS:
                out[key] = None if value is None else json.dumps(value, ensure_ascii=False)
            elif isinstance(value, TaskStatus):
                out[key] = value.value
            elif isinstance(value, bool):
                out[key] = int(value)
            else:
                out[key] = value
        return out

    @staticmethod
    def _decode(row: sqlite3.Row) -> TaskRecord:
        data = dict(row)
        for key in _JSON_LIST_FIELDS:
            data[key] = json.loads(data[key]) if data.get(key) else []
        for key in _JSON_OBJ_FIELDS:
            data[key] = json.loads(data[key]) if data.get(key) else None
        data["workspace_created"] = bool(data["workspace_created"])
        return TaskRecord.model_validate(data)

    # ------------------------------------------------------------------ tasks
    def insert_task(self, record: TaskRecord) -> None:
        fields = self._encode(record.model_dump())
        columns = ", ".join(fields)
        placeholders = ", ".join(f":{k}" for k in fields)
        with self._lock:
            self._conn.execute(f"INSERT INTO tasks ({columns}) VALUES ({placeholders})", fields)

    def get_task(self, task_id: str) -> TaskRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        return self._decode(row) if row else None

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = iso(utcnow())
        enc = self._encode(fields)
        assignments = ", ".join(f"{k} = :{k}" for k in enc)
        enc["_task_id"] = task_id
        with self._lock:
            self._conn.execute(f"UPDATE tasks SET {assignments} WHERE task_id = :_task_id", enc)

    def transition(self, task_id: str, target: TaskStatus, **fields: Any) -> bool:
        """Atomically move a task to ``target`` if its current status allows it."""
        sources = [s.value for s in predecessors(target)]
        if not sources:
            return False
        fields["status"] = target
        fields["updated_at"] = iso(utcnow())
        enc = self._encode(fields)
        assignments = ", ".join(f"{k} = :{k}" for k in enc)
        marks = ", ".join(f":_s{i}" for i in range(len(sources)))
        params = dict(enc)
        params.update({f"_s{i}": s for i, s in enumerate(sources)})
        params["_task_id"] = task_id
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE tasks SET {assignments} WHERE task_id = :_task_id AND status IN ({marks})",
                params,
            )
            return cur.rowcount == 1

    def list_tasks(
        self,
        *,
        agent: str | None = None,
        statuses: Iterable[str] | None = None,
        owner_instance: str | None = None,
        repository: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[TaskRecord], int]:
        where, params = [], []
        if agent:
            where.append("agent = ?")
            params.append(agent)
        if repository:
            # Windows paths: compare case-insensitively (stored value is git's toplevel as a Path).
            where.append("repository = ? COLLATE NOCASE")
            params.append(repository)
        status_list = list(statuses or [])
        if status_list:
            where.append(f"status IN ({', '.join('?' * len(status_list))})")
            params.extend(status_list)
        if owner_instance:
            where.append("owner_instance = ?")
            params.append(owner_instance)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        with self._lock:
            total = self._conn.execute(f"SELECT COUNT(*) FROM tasks {clause}", params).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT * FROM tasks {clause} ORDER BY created_at DESC, task_id DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return [self._decode(r) for r in rows], int(total)

    def active_tasks(self) -> list[TaskRecord]:
        tasks, _ = self.list_tasks(statuses=[s.value for s in ACTIVE_STATES], limit=10_000)
        return tasks

    def count_children(self, root_task_id: str, kind: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE kind = ? AND (parent_task_id = ? OR workspace_owner = ?)",
                (kind, root_task_id, root_task_id),
            ).fetchone()
        return int(row[0])

    def workspace_users(self, workspace: str) -> list[TaskRecord]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM tasks WHERE workspace = ?", (workspace,)).fetchall()
        return [self._decode(r) for r in rows]

    # ------------------------------------------------------------------ productivity telemetry
    def get_acceptance(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM task_acceptance WHERE task_id = ?", (task_id,)
            ).fetchone()
        return dict(row) if row else None

    def record_acceptance(self, task_id: str, supervisor: str, status: str, evidence: str) -> dict[str, Any]:
        """One verdict per terminal attempt. Identical reports are idempotent; do not rewrite history."""
        from ..errors import BridgeError

        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO task_acceptance VALUES (?, ?, ?, ?, ?)",
                (task_id, supervisor, status, evidence, iso(utcnow())),
            )
            row = self.get_acceptance(task_id)
        if not row or any(row[k] != v for k, v in {
            "supervisor": supervisor, "status": status, "evidence": evidence,
        }.items()):
            raise BridgeError("report_conflict", "task already has a different acceptance report")
        return row

    def record_workflow(self, repository: str, supervisor: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Atomically save an immutable report and claim each attempt exactly once across workflows."""
        from ..errors import BridgeError

        workflow_id = payload["workflow_id"]
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT * FROM workflow_reports WHERE workflow_id = ?", (workflow_id,)
                ).fetchone()
                if row:
                    if (row["repository"].casefold() != repository.casefold()
                            or row["supervisor"] != supervisor or row["payload"] != encoded):
                        raise BridgeError("report_conflict", "workflow_id already has a different report")
                    recorded_at = row["recorded_at"]
                else:
                    for task_id in payload["task_ids"]:
                        if self._conn.execute("SELECT 1 FROM workflow_tasks WHERE task_id = ?", (task_id,)).fetchone():
                            raise BridgeError("report_conflict", "a worker attempt already belongs to a workflow")
                    recorded_at = iso(utcnow())
                    self._conn.execute(
                        "INSERT INTO workflow_reports VALUES (?, ?, ?, ?, ?)",
                        (workflow_id, repository, supervisor, recorded_at, encoded),
                    )
                    self._conn.executemany(
                        "INSERT INTO workflow_tasks VALUES (?, ?)",
                        [(task_id, workflow_id) for task_id in payload["task_ids"]],
                    )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
        return {"workflow_id": workflow_id, "recorded_at": recorded_at}

    def list_workflows(self, repository: str, supervisor: str, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
        with self._lock:
            params = (repository, supervisor)
            where = "WHERE repository = ? COLLATE NOCASE AND supervisor = ?"
            total = self._conn.execute(f"SELECT COUNT(*) FROM workflow_reports {where}", params).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT * FROM workflow_reports {where} ORDER BY recorded_at DESC, workflow_id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [{**json.loads(row["payload"]), "recorded_at": row["recorded_at"]} for row in rows], int(total)

    def workflow_acceptances(self, workflow_ids: list[str], supervisor: str) -> dict[str, str]:
        """Read verdicts for a bounded sample, scoped to the reporting supervisor."""
        if not workflow_ids:
            return {}
        if len(workflow_ids) > 200:
            raise ValueError("at most 200 workflow IDs")
        marks = ", ".join("?" for _ in workflow_ids)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT a.task_id, a.status FROM task_acceptance a "
                f"JOIN workflow_tasks t ON t.task_id = a.task_id "
                f"JOIN workflow_reports w ON w.workflow_id = t.workflow_id "
                f"WHERE t.workflow_id IN ({marks}) AND a.supervisor = ? AND w.supervisor = ?",
                (*workflow_ids, supervisor, supervisor),
            ).fetchall()
        return {row["task_id"]: row["status"] for row in rows}

    # ------------------------------------------------------------------ events
    def add_event(self, task_id: str, agent: str, event_type: str, payload: dict[str, Any]) -> str:
        ts = iso(utcnow())
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (task_id, ts, agent, event_type, payload) VALUES (?, ?, ?, ?, ?)",
                (task_id, ts, agent, event_type, json.dumps(payload, ensure_ascii=False, default=str)),
            )
        return ts or ""

    def get_events(
        self, task_id: str, *, offset: int = 0, limit: int = 50, event_types: list[str] | None = None
    ) -> tuple[list[dict[str, Any]], int]:
        where = "task_id = ?"
        params: list[Any] = [task_id]
        if event_types:
            where += f" AND event_type IN ({', '.join('?' * len(event_types))})"
            params.extend(event_types)
        with self._lock:
            total = self._conn.execute(f"SELECT COUNT(*) FROM events WHERE {where}", params).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT ts, task_id, agent, event_type, payload FROM events WHERE {where} "
                "ORDER BY id LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        events = [
            {
                "timestamp": r["ts"],
                "task_id": r["task_id"],
                "agent": r["agent"],
                "event_type": r["event_type"],
                "payload": json.loads(r["payload"]),
            }
            for r in rows
        ]
        return events, int(total)

    def last_event(self, task_id: str, event_types: list[str] | None = None) -> dict[str, Any] | None:
        where = "task_id = ?"
        params: list[Any] = [task_id]
        if event_types:
            where += f" AND event_type IN ({', '.join('?' * len(event_types))})"
            params.extend(event_types)
        with self._lock:
            row = self._conn.execute(
                f"SELECT ts, event_type, payload FROM events WHERE {where} ORDER BY id DESC LIMIT 1", params
            ).fetchone()
        if not row:
            return None
        return {"timestamp": row["ts"], "event_type": row["event_type"], "payload": json.loads(row["payload"])}

    # ------------------------------------------------------------------ instances
    def register_instance(
        self,
        instance_id: str,
        pid: int,
        pid_created: float | None,
        supervisor: str | None,
        *,
        project: str | None = None,
        config_path: str | None = None,
        config_digest: str | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO instances "
                "(instance_id, pid, pid_created, supervisor, started_at, project, config_path, config_digest) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (instance_id, pid, pid_created, supervisor, iso(utcnow()), project, config_path, config_digest),
            )

    def list_instances(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM instances").fetchall()
        return [dict(r) for r in rows]

    def remove_instance(self, instance_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM instances WHERE instance_id = ?", (instance_id,))
