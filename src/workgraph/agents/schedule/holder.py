# SPDX-License-Identifier: Apache-2.0
"""Who holds the schedule's machine lock now (a hint, not the lock).

The holder of ``runner.machine_lock`` writes what it runs into a small note
next to the lock, so ``schedule run`` refused for a busy machine can name
the job it would wait for. A note of an ended process is ignored."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule.model import state_dir
from workgraph.state import read_json, write_json_atomic


def holder_file(paths: HubPaths) -> Path:
    return state_dir(paths) / ".lock-holder.json"


def note_holder(paths: HubPaths, what: str) -> None:
    """Called only by the holder of ``machine_lock``: what it runs now, so a
    refused ``schedule run`` can name the job it would wait for."""
    note = {
        "pid": os.getpid(),
        "what": what,
        "since": clock.local().isoformat(timespec="seconds"),
    }
    with contextlib.suppress(OSError):  # only a hint for a message
        write_json_atomic(holder_file(paths), note)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lock_holder(paths: HubPaths) -> str:
    """``job X (pid N, since T)`` for the live holder of ``machine_lock``,
    or "" when unknown (no note, or its process has ended)."""
    try:
        note = read_json(holder_file(paths), default={})
    except OSError:
        return ""
    if not isinstance(note, dict):
        return ""
    pid, what = note.get("pid"), note.get("what")
    if not isinstance(pid, int) or not isinstance(what, str) or not what:
        return ""
    if not _pid_alive(pid):
        return ""
    since = str(note.get("since", ""))
    return f"{what} (pid {pid}" + (f", since {since}" if since else "") + ")"
