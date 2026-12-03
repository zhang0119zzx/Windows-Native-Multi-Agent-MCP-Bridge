"""Minimal JSON-RPC-over-stdio client for short read-only queries (quota lookups).

Starts a CLI's protocol server (``codex app-server``, ``kiro-cli acp``), sends requests one at a
time, and kills the whole process tree on exit. Responses are only returned to the caller, never
logged: some methods of these servers return account details.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from ..errors import BridgeError
from .windows import ManagedProcess, ResolvedExecutable, iter_lines


class JsonRpcClient:
    def __init__(self, executable: ResolvedExecutable, args: list[str], *, cwd: str | Path,
                 env: dict[str, str] | None = None, jsonrpc_field: bool = True) -> None:
        self.executable = executable
        self.args = args
        self.cwd = cwd
        self.env = env
        self.jsonrpc_field = jsonrpc_field
        self._process: ManagedProcess | None = None
        self._responses: dict[int, dict[str, Any]] = {}
        self._arrived = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._next_id = 1

    async def __aenter__(self) -> JsonRpcClient:
        self._process = await ManagedProcess.start(self.executable, self.args, cwd=self.cwd, env=self.env, stdin=True)
        proc = self._process.proc
        self._tasks = [asyncio.create_task(self._read(proc.stdout)), asyncio.create_task(self._drain(proc.stderr))]
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._process is not None:
            await self._process.terminate_tree(wait_seconds=5)
            self._process.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _read(self, stream) -> None:
        async for line in iter_lines(stream):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and isinstance(obj.get("id"), int) and ("result" in obj or "error" in obj):
                self._responses[obj["id"]] = obj
                self._arrived.set()

    @staticmethod
    async def _drain(stream) -> None:
        async for _ in iter_lines(stream):
            pass

    async def _send(self, obj: dict[str, Any]) -> None:
        assert self._process is not None and self._process.proc.stdin is not None
        if self.jsonrpc_field:
            obj = {"jsonrpc": "2.0", **obj}
        try:
            self._process.proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
            await self._process.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError) as exc:
            raise BridgeError("process_error", f"{Path(self.executable.path).name} closed its input: {exc}") from exc

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"method": method}
        if params is not None:
            msg["params"] = params
        await self._send(msg)

    async def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30) -> Any:
        """Send a request and return its ``result``; raises BridgeError on an error response or timeout."""
        request_id = self._next_id
        self._next_id += 1
        await self._send({"method": method, "id": request_id, "params": params or {}})
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while request_id not in self._responses:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise BridgeError("timeout", f"no response to {method} within {timeout:.0f}s")
            if self._tasks and self._tasks[0].done():  # stdout closed: the server exited
                raise BridgeError("process_error", f"{Path(self.executable.path).name} exited before answering {method}")
            self._arrived.clear()
            try:
                await asyncio.wait_for(self._arrived.wait(), min(remaining, 1.0))
            except TimeoutError:
                pass
        response = self._responses.pop(request_id)
        if "error" in response:
            error = response.get("error") or {}
            raise BridgeError("agent_error", f"{method} failed: {str(error.get('message') or error)[:300]}")
        return response.get("result")
