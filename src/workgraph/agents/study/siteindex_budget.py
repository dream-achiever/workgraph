# SPDX-License-Identifier: Apache-2.0
"""How long the site index job's optional steps really take (2026-12-23).

The job guarded its post-crawl upkeep with a fixed guess (``UPKEEP_SECONDS``
= 120 s) while goal upkeep alone took 300 s (feature log p95) when local
models loaded the Mac; the job then ran into the scheduler's 900 s limit and
was killed 8 times on 2026-12-22 in upkeep, cards, the sign-in reminder and
the site review. Each optional step now records its own run time here, and
the job starts it only when the time left covers the longest of its last
:data:`KEEP` runs (never less than the step's fixed floor). A step that does
not fit waits for the next run (every 10 minutes); a run typed by hand has
no deadline and runs every step, as before.

State: ``~/.agents/study/siteindex/step-seconds.json``, step -> recent run
times in seconds (newest last)::

    {"upkeep": [88.0, 301.5], "remind": [4.2]}
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable, Generator
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

KEEP = 10  # recent run times kept per step


def path(paths: HubPaths) -> Path:
    from workgraph.agents.study import siteindex_store as store

    return store.root(paths) / "step-seconds.json"


def _load(paths: HubPaths) -> dict[str, list[float]]:
    try:
        raw = json.loads(path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):  # none yet, or broken: start again
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[float]] = {}
    for k, v in raw.items():
        if isinstance(v, list):
            out[str(k)] = [float(x) for x in v if isinstance(x, int | float)]
    return out


def need(paths: HubPaths, step: str, floor: float) -> float:
    """Seconds ``step`` needs: the longest of its recent runs, at least ``floor``."""
    return max([floor, *_load(paths).get(step, [])])


def record(paths: HubPaths, step: str, seconds: float) -> None:
    rows = _load(paths)
    rows[step] = [*rows.get(step, []), round(float(seconds), 1)][-KEEP:]
    with contextlib.suppress(OSError):  # a full disk never fails the job
        p = path(paths)
        p.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(p, json.dumps(rows, indent=1, sort_keys=True))


def late(
    paths: HubPaths, step: str, floor: float, left: float | None, margin: float
) -> str:
    """Why ``step`` waits for the next run ('' = run it now): the scheduler's
    time ``left`` is under what the step needs plus ``margin``."""
    if left is None:
        return ""  # typed by hand: no limit
    want = need(paths, step, floor)
    if left >= want + margin:
        return ""
    return f"{max(0.0, left):.0f}s left of this run, it needs ~{want:.0f}s"


@contextlib.contextmanager
def timed(
    paths: HubPaths, step: str, clock: Callable[[], float] = time.monotonic
) -> Generator[None]:
    """Record how long the ``with`` block took under ``step`` (also when it
    raised: a slow failure is still time the run spent)."""
    start = clock()
    try:
        yield
    finally:
        record(paths, step, clock() - start)
