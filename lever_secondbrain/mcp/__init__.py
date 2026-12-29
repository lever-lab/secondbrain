"""Pure-stdlib stdio MCP Server package for SecondBrain (Python 3.9+)."""

from __future__ import annotations

from typing import Any

__all__ = [
    "PROTOCOL_VERSION",
    "SERVER_NAME",
    "SERVER_VERSION",
    "TOOL_DEFINITIONS",
    "SecondBrainMCPServer",
    "main",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from . import server as _server

        return getattr(_server, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
