# SPDX-License-Identifier: Apache-2.0
"""A model job held back on a day with no model hours is not due: on Sat
2026-12-26 `career-coding` became an open defect only because it was a weekend."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import checks
from workgraph.agents.health.evidence import Run

SAT = dt.date(2026, 12, 26)
HOURS = "model-hours: outside model hours (09:00-17:30 mon-fri)"


@pytest.mark.parametrize(
    ("off", "held", "status", "why"),
    [
        ("weekend", [HOURS], "skip", "weekend"),
        ("holiday", [HOURS], "skip", "holiday"),
        ("", [HOURS], "fail", "held back: model-hours"),  # an office day: due
        ("weekend", [HOURS, "network: no default route"], "fail", "held back"),
    ],
)
def test_model_job_is_not_due_on_a_day_without_model_hours(
    off: str, held: list[str], status: str, why: str
) -> None:
    def run(day: dt.date, state: str, deferred: list[str]) -> Run:
        at = dt.datetime.combine(day, dt.time(10))
        return Run("career-coding", state, at, 1.0, deferred=deferred)

    runs = [run(SAT - dt.timedelta(days=1), "ok", []), run(SAT, "deferred", held)]
    now = dt.datetime.combine(SAT + dt.timedelta(days=1), dt.time(19))
    ctx = checks.Ctx(
        HubPaths(Path("/nonexistent")), now, runs, [], {}, lambda _d: off, None, {}
    )
    cell = checks.daily_job(ctx, SAT, "career-coding")
    assert (cell.status, cell.why[: len(why)]) == (status, why)
