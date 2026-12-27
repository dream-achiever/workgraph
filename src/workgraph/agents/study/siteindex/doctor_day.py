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
site is audited."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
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
