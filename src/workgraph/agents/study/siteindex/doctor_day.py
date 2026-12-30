# SPDX-License-Identifier: Apache-2.0
"""When the site doctor's daily part runs (snapshot, full I1-I5 check, stuck
sites, random audit pages).

It used to wait until the goal audit had read every site that same day. With
718 sites and about 50 audited in 100 minutes (2026-12-27) that day never
came: the full check, the doctor's totals and the snapshot the goal split
(``goal_flow``) compares with all stayed a day old. In a scheduled run the
daily part now goes first when the time left covers it; the audit then goes
on over the day's runs (``audit_days.reopen``). A run typed by hand, or one
without the time, does as before: the audit first, the daily part once every
site is audited.

Every pass over the sites also checks the scheduler's own stop (:func:`each`):
the daily part and the report's progress table had no check and were killed at
900 s on a busy Mac, losing the day's state (2026-12-30 10:08 and 13:26)."""

from __future__ import annotations

import datetime as dt
import sqlite3
import time
from collections.abc import Callable, Iterator
from typing import Any

from workgraph.agents.context import HubPaths

STEP = "doctor-daily"
FLOOR = 60.0  # 48 s on 718 sites (2026-12-27); later runs learn it (``budget``)


def fits(paths: HubPaths, deadline: float | None) -> bool:
    """The daily part goes before the audit: a scheduled run whose own stop
    is far enough away. It may use the sign-in step's share, once a day."""
    from workgraph.agents.schedule import deadline as step
    from workgraph.agents.study.siteindex import budget
    from workgraph.agents.study.siteindex import run as srun

    left = step.seconds_left()
    if deadline is None or left is None:
        return False
    return not budget.late(paths, STEP, FLOOR, left, srun.STOP_MARGIN)


# seconds kept free: the job's stop margin plus one wait for a busy index
EACH_MARGIN = 60.0
PROGRESS_SECONDS = 60.0  # the progress table's share of a scheduled run


def out_of_time() -> bool:
    """Is the scheduler about to stop this run? Never for a run by hand."""
    from workgraph.agents.schedule import deadline as step

    left = step.seconds_left()
    return left is not None and left < EACH_MARGIN


def progress_late(
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[], bool]:
    """The time check of the report's progress table (``daily.days``)."""
    from workgraph.agents.schedule import deadline as step

    if step.seconds_left() is None:
        return lambda: False
    end = clock() + PROGRESS_SECONDS
    return lambda: clock() >= end or out_of_time()


def each(
    paths: HubPaths,
    hosts: list[str],
    log: Callable[[str], None],
    fn: Callable[[sqlite3.Connection, str], Any],
) -> Iterator[tuple[str, Any]]:
    """``fn`` on every site's index; a scheduled run stops before the site it
    has no time for and says how many wait."""
    from workgraph.agents.study.siteindex import store

    for n, host in enumerate(hosts):
        if out_of_time():
            log(f"site doctor: out of time; {len(hosts) - n} sites wait for a next run")
            return
        try:
            with store.connect(paths, host, create=False) as con:
                yield host, fn(con, host)
        except sqlite3.Error as exc:  # an empty or foreign graph.db
            log(f"site doctor: {host} skipped ({type(exc).__name__}: {exc})")


def unread_pages(
    paths: HubPaths, log: Callable[[str], None]
) -> dict[str, list[dict[str, Any]]]:
    """Pages that matter read as almost nothing, per site (``unread.pages``).
    A site this run had no time for keeps its last result, so the total does
    not drop because fewer sites were looked at."""
    from workgraph.agents.study.siteindex import doctor, unread

    seen = dict(doctor._each(paths, log, lambda c, h: unread.pages(c)))
    old = doctor._read(doctor.folder(paths) / "unread.json", {}).get("hosts") or {}
    rows = {h: seen.get(h, old.get(h)) for h in doctor._hosts(paths)}
    return {h: got for h, got in rows.items() if got}


def part(
    paths: HubPaths,
    cfg: Any,
    state: dict[str, Any],
    today: dt.date,
    log: Callable[[str], None],
) -> None:
    """The daily part; the day is saved at once, so an audit the scheduler
    stops afterwards does not make the next run do it again."""
    from workgraph import featurelog
    from workgraph.agents.study.siteindex import budget, doctor

    with budget.timed(paths, STEP):
        with featurelog.span("daily"):
            doctor.daily(paths, state, today, log)
        with featurelog.span("random-audit"):
            doctor.random_picks(paths, cfg, today, log)
    doctor._write(doctor.folder(paths) / "state.json", state)
