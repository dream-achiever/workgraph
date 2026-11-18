# SPDX-License-Identifier: Apache-2.0
"""Agent hub: one MCP registry, skills folder and instructions file shared by
every IDE and AI agent on the machine (``workgraph agents``, ADR-0042).

The names below load lazily: hooks (guard, triggers, handoff) import a
submodule of this package on every prompt or tool call, and importing the
whole sync machinery first would cost them about 150 ms each time.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from workgraph.agents.context import HubPaths, SyncContext
    from workgraph.agents.sync import SyncReport, run_sync

__all__ = ["HubPaths", "SyncContext", "SyncReport", "run_sync"]


def __getattr__(name: str) -> Any:
    if name in ("HubPaths", "SyncContext"):
        from workgraph.agents import context

        return getattr(context, name)
    if name in ("SyncReport", "run_sync"):
        from workgraph.agents import sync

        return getattr(sync, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
