"""Read, validate and safely write ``agents.toml`` for AgentBridge Manager.

Every write: parse the current file with tomlkit (keeps comments and hand-written keys) ->
apply one change -> validate the full result with the same model as the MCP server -> back up
the current file -> write a temp file and atomically replace the original. Nothing is written
when validation fails.
"""

from __future__ import annotations

import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.toml_document import TOMLDocument

from ..config import BridgeConfig, _default_agents, default_base_dir, digest_bytes, parse_config_text, resolve_config_path
from ..errors import BridgeError

BACKUP_INFIX = ".agentbridge-backup-"
MAX_BACKUPS = 30
_BACKUP_SUFFIX_RE = re.compile(r"^\d{17}$")


@dataclass
class ConfigState:
    path: Path
    exists: bool
    text: str
    digest: str | None
    config: BridgeConfig | None
    error: str | None


def default_config_path(cli_path: str | None) -> Path:
    """The file the MCP server would read, or the default location where it will be created."""
    found = resolve_config_path(cli_path)
    return (found or default_base_dir() / "agents.toml").resolve()


def _seed_text(example: Path | None) -> str:
    if example and example.is_file():
        return example.read_text(encoding="utf-8")
    return "# AgentBridge configuration (created by AgentBridge Manager)\n"


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{secrets.token_hex(3)}")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    for attempt in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # a reader (MCP server starting) holds the file for a moment
            if attempt == 9:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.1)


# ---------------------------------------------------------------------------
# tomlkit helpers used by the page handlers
# ---------------------------------------------------------------------------


def child(container: Any, key: str, *, super_table: bool = False) -> Any:
    """Return container[key], creating an empty table when missing."""
    if key not in container:
        if isinstance(container, TOMLDocument) and container.body and not tomlkit.dumps(container).endswith("\n\n"):
            container.add(tomlkit.nl())  # blank line before a new top-level section
        container[key] = tomlkit.table(is_super_table=super_table)
    return container[key]


def set_value(container: Any, key: str, value: Any) -> None:
    """Set a key; None removes it (so the built-in default applies)."""
    if value is None:
        if key in container:
            del container[key]
        return
    container[key] = value


def agents_table(doc: TOMLDocument) -> Any:
    """``[agents]``; when the file has none the server uses built-in defaults, so materialize them
    first, otherwise adding one agent would silently drop the default ones."""
    if "agents" not in doc:
        agents = tomlkit.table(is_super_table=True)
        for agent_id, cfg in _default_agents().items():
            table = tomlkit.table()
            table["enabled"] = cfg.enabled
            table["adapter"] = cfg.adapter
            table["executable"] = cfg.executable
            table["max_concurrent_tasks"] = cfg.max_concurrent_tasks
            agents[agent_id] = table
        doc["agents"] = agents
    return doc["agents"]


class ConfigStore:
    def __init__(self, path: Path, *, data_dir: str, example: Path | None = None) -> None:
        self.path = path
        #: the Manager keeps the data dir it started with (changing it needs a restart)
        self.data_dir = data_dir
        self.example = example
        self._lock = threading.RLock()
        self._cache: tuple[tuple[int, int] | None, ConfigState] | None = None

    # ------------------------------------------------------------------ read
    def _stamp(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _read(self) -> ConfigState:
        if not self.path.is_file():
            return ConfigState(self.path, False, "", None, self._finish(parse_config_text("", "defaults"), None), None)
        data = self.path.read_bytes()
        digest = digest_bytes(data)
        try:
            text = data.decode("utf-8")
            config = self._finish(parse_config_text(text, str(self.path)), digest)
            return ConfigState(self.path, True, text, digest, config, None)
        except UnicodeDecodeError as exc:
            return ConfigState(self.path, True, "", digest, None, f"{self.path} is not UTF-8: {exc}")
        except BridgeError as exc:
            return ConfigState(self.path, True, data.decode("utf-8", errors="replace"), digest, None, exc.message)

    def _finish(self, config: BridgeConfig, digest: str | None) -> BridgeConfig:
        config.data_dir = self.data_dir
        config.source_path = str(self.path) if digest else None
        config.config_digest = digest
        return config

    def state(self, *, force: bool = False) -> ConfigState:
        with self._lock:
            stamp = self._stamp()
            if not force and self._cache and self._cache[0] == stamp:
                return self._cache[1]
            state = self._read()
            self._cache = (stamp, state)
            return state

    def config(self) -> BridgeConfig:
        state = self.state()
        if state.config is None:
            raise BridgeError("config_error", state.error or "invalid configuration")
        return state.config

    # ------------------------------------------------------------------ write
    def edit(self, mutate: Callable[[TOMLDocument], None]) -> ConfigState:
        """Apply ``mutate`` to the parsed document, validate, back up, write atomically."""
        with self._lock:
            exists = self.path.is_file()
            raw = self.path.read_bytes().decode("utf-8") if exists else _seed_text(self.example)
            newline = "\r\n" if "\r\n" in raw else "\n"
            try:
                doc = tomlkit.parse(raw.replace("\r\n", "\n"))
            except Exception as exc:  # noqa: BLE001 - tomlkit raises several error types
                raise BridgeError("config_error", f"cannot parse {self.path}: {exc}") from exc
            mutate(doc)
            text = tomlkit.dumps(doc)
            parse_config_text(text, str(self.path))  # raises BridgeError(config_error)
            if exists:
                self._backup_locked()
            _write_atomic(self.path, text.replace("\n", newline).encode("utf-8"))
            self._cache = None
            return self.state(force=True)

    # ------------------------------------------------------------------ backups
    def _backup_locked(self) -> Path | None:
        if not self.path.is_file():
            return None
        stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")[:17]
        target = self.path.with_name(f"{self.path.name}{BACKUP_INFIX}{stamp}")
        while target.exists():
            time.sleep(0.002)
            stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")[:17]
            target = self.path.with_name(f"{self.path.name}{BACKUP_INFIX}{stamp}")
        _write_atomic(target, self.path.read_bytes())
        for old in self.backups()[MAX_BACKUPS:]:
            (self.path.parent / old["name"]).unlink(missing_ok=True)
        return target

    def backup(self) -> Path | None:
        with self._lock:
            return self._backup_locked()

    def backups(self) -> list[dict[str, Any]]:
        prefix = f"{self.path.name}{BACKUP_INFIX}"
        items = []
        if self.path.parent.is_dir():
            for entry in self.path.parent.iterdir():
                suffix = entry.name[len(prefix):] if entry.name.startswith(prefix) else ""
                if entry.is_file() and _BACKUP_SUFFIX_RE.match(suffix):
                    stat = entry.stat()
                    items.append({"name": entry.name, "size": stat.st_size,
                                  "time": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")})
        return sorted(items, key=lambda i: i["name"], reverse=True)

    def restore(self, name: str) -> ConfigState:
        """Replace the config file with one of its own backups (after backing up the current one)."""
        with self._lock:
            if name not in {b["name"] for b in self.backups()}:
                raise BridgeError("invalid_argument", f"unknown backup {name!r}")
            data = (self.path.parent / name).read_bytes()
            try:
                parse_config_text(data.decode("utf-8"), name)
            except UnicodeDecodeError as exc:
                raise BridgeError("config_error", f"backup {name} is not UTF-8: {exc}") from exc
            self._backup_locked()
            _write_atomic(self.path, data)
            self._cache = None
            return self.state(force=True)


__all__ = ["ConfigState", "ConfigStore", "agents_table", "child", "default_config_path", "set_value"]
