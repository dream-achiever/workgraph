# SPDX-License-Identifier: Apache-2.0
"""Phase 1.5+ MCP walking skeleton — tools registered in ``server``."""

from __future__ import annotations

from typing import Any

__all__ = [
    "ContextError",
    "ContextRequest",
    "build_context",
    "create_mcp_server",
    "run_stdio",
]


def __getattr__(name: str) -> Any:
    if name in {"ContextError", "ContextRequest", "build_context"}:
        from workgraph.mcp import context as _context

        return getattr(_context, name)
    if name in {"create_mcp_server", "run_stdio"}:
        from workgraph.mcp import server as _server

        return getattr(_server, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
