"""Error type shared by all layers. MCP tools turn it into ``[code] message``."""

from __future__ import annotations


class BridgeError(Exception):
    """An expected, user-facing error with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"
