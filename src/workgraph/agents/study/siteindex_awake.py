# SPDX-License-Identifier: Apache-2.0
"""Keep the Mac from idle sleep while the site index has work (2026-12-17).

The `study-sites` job runs back to back while online, but macOS idle sleep
(after a minute or so without typing) stopped it for hours: no run from
00:34 to 09:00 on 2026-12-16 with the lid open. ``hold`` starts macOS's own
``/usr/bin/caffeinate -i -s -t SECONDS``: a temporary request, like a video
player's, that lapses by itself after ``SECONDS``. Each run renews it, so it
lasts only while runs keep coming (online, pages left); offline, or with
nothing to read, no run renews it and the Mac sleeps as its settings say.
No system setting (System Settings, ``pmset``) is read or changed; the
display still sleeps; a closed lid still sleeps (macOS rule). Config
``site_keep_awake`` (default off): ``study config --site-keep-awake on``.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_store as store
from workgraph.state import write_text_atomic

CAFFEINATE = "/usr/bin/caffeinate"
# one run (up to ~15 min) + the gap to the next trigger + margin
HOLD_SECONDS = 30 * 60
Spawn = Callable[[list[str]], int]  # argv -> pid


def _spawn(argv: list[str]) -> int:
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # outlives the job's process group
        close_fds=True,
    )
    return int(proc.pid)


def _is_caffeinate(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    out = subprocess.run(
        ["/bin/ps", "-p", str(pid), "-o", "comm="],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    ).stdout
    return out.strip().endswith("caffeinate")


def state_file(paths: HubPaths) -> Path:
    return store.root(paths) / "awake.json"


def _read(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(state_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def supported() -> bool:
    return sys.platform == "darwin" and Path(CAFFEINATE).exists()


def hold(
    paths: HubPaths,
    seconds: int = HOLD_SECONDS,
    spawn: Spawn = _spawn,
    running: Callable[[int], bool] = _is_caffeinate,
    now: Callable[[], float] = time.time,
    can: Callable[[], bool] = supported,
) -> str:
    """Keep idle sleep away for ``seconds`` from now; returns what it did:
    ``started``, ``kept`` (the held request still has over half its time),
    or ``unsupported``. Never raises."""
    if not can():
        return "unsupported"
    st = _read(paths)
    pid = int(st.get("pid") or 0)
    alive = pid > 0 and running(pid)
    if alive and float(st.get("until") or 0) - now() > seconds / 2:
        return "kept"
    try:
        new = spawn([CAFFEINATE, "-i", "-s", "-t", str(int(seconds))])
    except OSError:
        return "unsupported"
    if alive:  # the new request is up: drop the old one
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    p = state_file(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps({"pid": new, "until": now() + seconds}))
    return "started"


def release(paths: HubPaths, running: Callable[[int], bool] = _is_caffeinate) -> bool:
    """End the held request now (offline, nothing left); True if one ended."""
    pid = int(_read(paths).get("pid") or 0)
    with contextlib.suppress(OSError):
        state_file(paths).unlink()
    if pid > 0 and running(pid):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
            return True
    return False
