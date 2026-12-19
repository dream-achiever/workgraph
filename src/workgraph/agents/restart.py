# SPDX-License-Identifier: Apache-2.0
"""Restart tracker: which clients still run an old MCP config (B3.6).

A client loads its MCP servers when it starts. After ``agents sync`` changes a
client's MCP section, a client process that was already running keeps the old
servers until it restarts, and nobody knew which ones those were.

:func:`record_changes` stores, per client, when its MCP section last changed
(``~/.mcp/restart.json``). :func:`pending_restarts` compares that time with the
start time of the client's running processes (``ps``): a client is pending only
when a process of it started **before** the change. A client with no running
process has nothing to restart, so its record is dropped. This is measured
(principle 6), not a reminder that something "might" need a restart.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

# Main-process command lines (``ps -o args``) per client. Helpers are not
# matched, so one app counts once.
PROCESS_PATTERNS: dict[str, str] = {
    "claude": r"(^|/)claude( |$)",
    "cursor": r"/Cursor\.app/Contents/MacOS/Cursor( |$)",
    "vscode": r"/Visual Studio Code\.app/Contents/MacOS/(Code|Electron)( |$)",
    "junie": r"/(IntelliJ IDEA|PyCharm|WebStorm|GoLand)[^/]*\.app/Contents/MacOS/",
    "kiro": r"/Kiro\.app/Contents/MacOS/",
    "copilot": r"(^|/)copilot( |$)",
    "gemini": r"(^|/)gemini( |$)",
    "codex": r"(^|/)codex( |$)",
    "opencode": r"(^|/)opencode( |$)",
}
LSTART = "%a %b %d %H:%M:%S %Y"
_CHANGE_RE = re.compile(r"^([\w-]+): \+")

ProcessLister = Callable[[], list[tuple[float, str]]]


def state_path(paths: HubPaths) -> Path:
    return paths.mcp_dir / "restart.json"


def _load(paths: HubPaths) -> dict[str, float]:
    try:
        data = json.loads(state_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}


def _save(paths: HubPaths, data: dict[str, float]) -> None:
    path = state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def changed_clients(changes: list[str]) -> list[str]:
    """Clients whose MCP section a sync changed (``"<client>: +name"`` lines)."""
    return sorted({m.group(1) for c in changes if (m := _CHANGE_RE.match(c))})


def record_changes(
    paths: HubPaths, changes: list[str], *, now: float | None = None
) -> list[str]:
    clients = changed_clients(changes)
    if clients:
        data = _load(paths)
        stamp = time.time() if now is None else now
        data.update({c: stamp for c in clients})
        _save(paths, data)
    return clients


def list_processes() -> list[tuple[float, str]]:
    """``(start_epoch, args)`` for every process, via ``ps``; [] on failure."""
    try:
        result = subprocess.run(
            ["ps", "-axo", "lstart=,args="],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in result.stdout.splitlines():
        # lstart is fixed width: "Mon Nov  9 11:15:53 2026"
        stamp, args = line[:24], line[24:].strip()
        try:
            parsed = time.strptime(" ".join(stamp.split()), LSTART)
            start = time.mktime(parsed)
        except ValueError:
            continue
        rows.append((start, args))
    return rows


def pending_restarts(
    paths: HubPaths, *, processes: ProcessLister = list_processes
) -> list[tuple[str, str]]:
    """``(client, changed-at)`` for clients with a process older than the change."""
    data = _load(paths)
    if not data:
        return []
    procs = processes()
    out, keep = [], {}
    for client, changed in sorted(data.items()):
        pattern = PROCESS_PATTERNS.get(client)
        if pattern is None:
            continue
        running = [start for start, args in procs if re.search(pattern, args)]
        if not running:
            continue  # nothing open: the next start loads the new config
        if min(running) < changed:
            keep[client] = changed
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(changed))
            out.append((client, when))
    if keep != data and procs:
        _save(paths, keep)  # forget clients that restarted or are closed
    return out
