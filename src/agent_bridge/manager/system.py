"""Machine facts for the Manager: Windows version, running MCP server instances, health cache."""

from __future__ import annotations

import asyncio
import platform
import sys
from typing import Any

from ..adapters.registry import AgentRegistry
from ..config import BridgeConfig
from ..models import iso, utcnow
from ..processes.windows import is_same_process_alive
from ..security.permissions import redact
from ..storage.sqlite import Storage
from .registration import norm


def windows_info() -> dict[str, Any]:
    info: dict[str, Any] = {"product": platform.system(), "display_version": None, "build": None, "ubr": None}
    if sys.platform != "win32":
        info["label"] = platform.platform()
        return info
    build = sys.getwindowsversion().build
    info["build"] = build
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
            def read(name: str) -> Any:
                try:
                    return winreg.QueryValueEx(key, name)[0]
                except OSError:
                    return None

            product = read("ProductName") or "Windows"
            info["display_version"] = read("DisplayVersion") or read("ReleaseId")
            info["ubr"] = read("UBR")
    except OSError:
        product = "Windows"
    if build >= 22000:  # Windows 11 still reports "Windows 10" in ProductName
        product = product.replace("Windows 10", "Windows 11")
    info["product"] = product
    ubr = f".{info['ubr']}" if info["ubr"] is not None else ""
    info["label"] = f"{product} {info['display_version'] or ''} (build {build}{ubr})".replace("  ", " ")
    return info


def live_instances(storage: Storage, config: BridgeConfig | None) -> list[dict[str, Any]]:
    """MCP server instances registered in the shared database whose process is still alive.

    Read-only: stale rows are left for the MCP servers' own startup recovery to remove."""
    items = []
    current_path = norm(config.source_path) if config and config.source_path else ""
    current_digest = config.config_digest if config else None
    for inst in storage.list_instances():
        if not is_same_process_alive(inst.get("pid"), inst.get("pid_created")):
            continue
        digest = inst.get("config_digest")
        path = inst.get("config_path")
        if digest is None and path is None:
            config_state = "unknown"
        elif norm(path) != current_path:
            config_state = "other_file"
        elif digest == current_digest:
            config_state = "current"
        else:
            config_state = "stale"
        items.append({**inst, "config_state": config_state})
    return sorted(items, key=lambda i: i.get("started_at") or "", reverse=True)


class HealthCache:
    """Results of the last health check per agent (kept in memory by the Manager process)."""

    def __init__(self) -> None:
        self.results: dict[str, dict[str, Any]] = {}
        self.checked_at: str | None = None

    def forget(self, agent_id: str) -> None:
        self.results.pop(agent_id, None)

    async def run(self, config: BridgeConfig, agent_ids: list[str] | None = None) -> None:
        registry = AgentRegistry(config)
        ids = agent_ids or registry.ids()

        async def one(agent_id: str) -> dict[str, Any]:
            entry = registry.entries.get(agent_id)
            if entry is None:
                return {"agent": agent_id, "status": "config_error", "available": False, "detail": "not configured"}
            if entry.adapter is None:
                return {"agent": agent_id, "status": "config_error", "available": False, "detail": entry.error,
                        "checked_at": iso(utcnow())}
            try:
                return (await entry.adapter.check_availability()).model_dump()
            except Exception as exc:  # noqa: BLE001
                return {"agent": agent_id, "status": "error", "available": False, "detail": redact(str(exc)),
                        "checked_at": iso(utcnow())}

        results = await asyncio.gather(*(one(a) for a in ids))
        for result in results:
            self.results[result["agent"]] = result
        self.checked_at = iso(utcnow())
