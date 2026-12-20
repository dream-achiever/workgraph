# SPDX-License-Identifier: Apache-2.0
"""How long an application takes: minutes from opening a card's apply link
to pressing "I applied" on the leads board.

The board server appends one row per event to
``~/.agents/career/leads/apply-times.jsonl`` with the locked append of the
state layer; a row holds only the lead id, the event and its time::

    {"id": "11e5fb11", "ev": "opened", "at": "2026-12-20T10:41:07+05:30"}

``ev`` is ``opened`` (the apply link), ``applied`` ("I applied") or
``undo`` (takes the lead's last ``applied`` back). An application counts
only when its lead was opened before it: no open event, nothing counted.
"""

from __future__ import annotations

import datetime as dt
import statistics
from pathlib import Path
from typing import Any

from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.context import HubPaths
from workgraph.agents.hub.career_store import append_row, now_iso, read_rows

EVENTS = ("opened", "applied", "undo")
WINDOW_DAYS = 14  # the median covers applications this recent


def path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "apply-times.jsonl"


def record(
    paths: HubPaths, lead_id: str, ev: str, now: dt.datetime | None = None
) -> None:
    if ev not in EVENTS:
        raise ValueError(f"event {ev!r}: one of {', '.join(EVENTS)}")
    append_row(path(paths), {"id": lead_id, "ev": ev, "at": now_iso(now)})


def _at(row: dict[str, Any]) -> dt.datetime | None:
    try:
        at = dt.datetime.fromisoformat(str(row.get("at", "")))
    except ValueError:
        return None
    return at if at.tzinfo else at.astimezone()  # naive = laptop zone


def samples(paths: HubPaths) -> list[tuple[dt.datetime, float]]:
    """``(applied at, minutes since the last open before it)``, one per
    application still standing (an undo takes its lead's last one back)."""
    opened: dict[str, dt.datetime] = {}
    done: dict[str, list[tuple[dt.datetime, float]]] = {}
    rows = [(at, r) for r in read_rows(path(paths)) if (at := _at(r)) is not None]
    for at, r in sorted(rows, key=lambda t: t[0]):
        lid, ev = str(r.get("id", "")), r.get("ev")
        if ev == "opened":
            opened[lid] = at
        elif ev == "applied" and lid in opened:
            done.setdefault(lid, []).append(
                (at, (at - opened[lid]).total_seconds() / 60)
            )
        elif ev == "undo" and done.get(lid):
            done[lid].pop()
    return sorted(s for rows_ in done.values() for s in rows_)


def median_minutes(
    paths: HubPaths, now: dt.datetime, days: int = WINDOW_DAYS
) -> tuple[float | None, int]:
    """(median minutes per application over the last ``days`` days, how many
    applications it is the median of); ``(None, 0)`` when there are none."""
    since = now - dt.timedelta(days=days)
    mins = [m for at, m in samples(paths) if since <= at <= now]
    return (statistics.median(mins) if mins else None), len(mins)


def applied_this_week(
    jobs: list[dict[str, Any]], cfg: cfgmod.LeadsConfig, now: dt.datetime
) -> int:
    """Pipeline jobs past ``lead`` whose first move to ``applied`` falls in
    this week (Monday on, the leads config's zone)."""
    today = cfgmod.today(cfg, now)
    monday = today - dt.timedelta(days=today.weekday())
    n = 0
    for j in jobs:
        if j.get("stage") in ("lead", None):  # undo moves it back to lead
            continue
        times = [
            at
            for h in j.get("history") or []
            if h.get("stage") == "applied" and (at := _at(h)) is not None
        ]
        if times and monday <= min(times).astimezone(cfg.zone()).date() <= today:
            n += 1
    return n


def summary(
    paths: HubPaths,
    cfg: cfgmod.LeadsConfig,
    jobs: list[dict[str, Any]],
    now: dt.datetime | None = None,
) -> str:
    """ "median 12 min per application (last 14 days, 5 timed) · 3
    applications this week" """
    now = now or dt.datetime.now(cfg.zone())
    med, n = median_minutes(paths, now)
    timed = (
        f"median {med:.0f} min per application (last {WINDOW_DAYS} days, {n} timed)"
        if med is not None
        else f"median minutes per application: none timed in the last "
        f"{WINDOW_DAYS} days"
    )
    week = applied_this_week(jobs, cfg, now)
    return f"{timed} · {week} application(s) this week"
