# SPDX-License-Identifier: Apache-2.0
"""Terminal helpers shared by hub commands (ADR-0105).

Moved out of the entry module ``workgraph.agents.cli`` (which keeps the old
names ``_ask``, ``_print_sync`` and ``restart_hint``), so hub modules such as
``pending`` and ``localmodels.cli`` no longer import the entry layer.
"""

from __future__ import annotations

import sys

from workgraph.agents.context import HubPaths


def ask(prompt: str) -> str | None:
    """A line from the terminal, or None when stdin is not interactive."""
    if not sys.stdin.isatty():
        return None
    try:
        return input(prompt)
    except EOFError:
        return None


def print_sync(paths: HubPaths) -> None:
    from workgraph.agents.resync import run_sync

    report = run_sync(paths, projects=False)
    print(f"{len(report.changes)} change(s) synced")
    for line in restart_hint(report.changes):
        print(line)


def restart_hint(changes: list[str]) -> list[str]:
    """Clients whose MCP section changed must restart to load it."""
    import re as _re

    clients = sorted(
        {m.group(1) for c in changes if (m := _re.match(r"^([\w-]+): \+", c))}
    )
    if not clients:
        return []
    return [
        f"restart to load the new MCP servers: {', '.join(clients)} "
        "(Claude Code: new session or /mcp)"
    ]
