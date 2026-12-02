"""``agent-bridge manager`` / ``python -m agent_bridge.manager``: start the local web UI.

The Manager is optional and independent: it never starts the scheduler, so closing it does not
affect running MCP servers or worker tasks.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

from .. import __version__
from ..config import BridgeConfig, parse_config_text, resolve_data_dir
from ..errors import BridgeError
from .config_store import ConfigStore, default_config_path
from .registration import REPO_ROOT

HOST = "127.0.0.1"  # never configurable: the Manager must not be reachable from the network


def _parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="agent-bridge manager", description="AgentBridge Manager (local web UI)")
    p.add_argument("--port", type=int, help="port on 127.0.0.1 (default: [manager].port or 8765)")
    p.add_argument("--config", help="path of agents.toml (default: same resolution as the MCP server)")
    p.add_argument("--data-dir", help="runtime data directory (default: same resolution as the MCP server)")
    p.add_argument("--no-browser", action="store_true", help="do not open the default browser")
    return p.parse_args(argv)


def _existing_manager(port: int) -> bool | None:
    """True = our Manager answers on the port, False = something else, None = port is free."""
    try:
        with socket.create_connection((HOST, port), timeout=0.5):
            pass
    except OSError:
        return None
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/healthz", timeout=2) as resp:  # noqa: S310 - loopback
            return json.loads(resp.read()).get("app") == "agentbridge-manager"
    except Exception:  # noqa: BLE001
        return False


def build_store(config_arg: str | None, data_dir_arg: str | None) -> tuple[ConfigStore, BridgeConfig | None]:
    path = default_config_path(config_arg)
    parsed: BridgeConfig | None = None
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        parsed = parse_config_text(text, str(path))
    except (BridgeError, UnicodeDecodeError, OSError):
        parsed = None
    data_dir, _ = resolve_data_dir(parsed or BridgeConfig(), data_dir_arg)
    store = ConfigStore(path, data_dir=data_dir, example=REPO_ROOT / "configs" / "agents.example.toml")
    return store, parsed


def main(argv: list[str] | None = None) -> None:
    args = _parse(argv)
    store, parsed = build_store(args.config, args.data_dir)
    port = args.port or (parsed.manager.port if parsed else 8765)
    url = f"http://{HOST}:{port}/"
    existing = _existing_manager(port)
    if existing:
        print(f"AgentBridge Manager is already running at {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return
    if existing is False:
        print(f"port {port} on {HOST} is used by another program; start with --port <n> or change [manager].port",
              file=sys.stderr)
        raise SystemExit(2)

    import uvicorn

    from .app import create_app

    app, _ = create_app(store, port=port)
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=port, log_level="warning", access_log=False,
                                           lifespan="off"))

    def announce() -> None:
        while not server.started and not server.should_exit:
            time.sleep(0.1)
        if server.started:
            print(f"AgentBridge Manager {__version__}: {url}")
            print(f"  config:   {store.path}{'' if store.path.is_file() else ' (not created yet: built-in defaults)'}")
            print(f"  data dir: {store.data_dir}")
            print("  Close this window or press Ctrl+C to stop. Running MCP servers and tasks are not affected.")
            if not args.no_browser:
                webbrowser.open(url)

    threading.Thread(target=announce, daemon=True).start()
    try:
        asyncio.run(server.serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":  # pragma: no cover
    main()


__all__ = ["main", "build_store"]
