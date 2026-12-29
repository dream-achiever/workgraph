# SPDX-License-Identifier: Apache-2.0
"""Grid issues that were not real, or stayed open once over (2026-12-29 hub).

* 5cf9e2: ``agenthub.localai.ensure never ran (slot 00:07)`` was filed at
  09:01, minutes after the Mac came back; the job ran at 09:13.
* 51df11 and 5cf9e2 stayed open for days although the grid no longer showed
  the miss: a weekend is not due, and the job had run.
"""

from __future__ import annotations

import datetime as dt

import pytest

from workgraph.agents.health import issues, providers, waits
from workgraph.agents.health.checks import Cell
from workgraph.agents.health.evidence import Run
from workgraph.agents.health.issues import Entry
from workgraph.agents.schedule.model import Job, Step

DAY = dt.date(2026, 12, 29)
JOB = "agenthub.localai.ensure"


def _at(hh: int, mm: int, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hh, mm))


def _never_ran(now: dt.datetime, *today: tuple[str, str, dt.datetime]) -> list[str]:
    jobs = {JOB: Job(JOB, [Step(["true"])], at=["00:07", "12:07"])}
    before = Run(JOB, "ok", _at(22, 7, DAY - dt.timedelta(days=1)), 1.0)
    runs = [before, *(Run(j, s, t, 1.0) for j, s, t in today)]
    return waits.never_ran(runs, jobs, DAY, now, True)


NIGHT = ("other", "deferred", _at(3, 0))  # a dark wake: offline, nothing ran
AWAKE = ("other", "ok", _at(8, 22))


@pytest.mark.parametrize(
    ("now", "missed"),
    [
        (_at(3, 5), False),  # only a dark wake since the slot
        (_at(9, 1), False),  # awake for 39 minutes: the queue is still busy
        (_at(10, 30), True),  # awake for two hours and still not run
        (_at(9, 0, DAY + dt.timedelta(days=1)), True),  # the day is over
    ],
)
def test_a_job_is_missed_only_two_hours_after_the_mac_is_back(
    now: dt.datetime, missed: bool
) -> None:
    today = [r for r in (NIGHT, AWAKE) if r[2] <= now]
    want = [f"{JOB} never ran (slot 00:07)"] if missed else []
    assert _never_ran(now, *today) == want


def _ledger(feature: str, why: str) -> dict[str, Entry]:
    ledger: dict[str, Entry] = {}
    cells = [Cell(feature, DAY, "fail", why)]
    issues.update(ledger, providers.from_cells(cells), _at(9, 1))
    assert [e.state for e in ledger.values()] == ["open"]
    return ledger


def _again(ledger: dict[str, Entry], cells: list[Cell]) -> Entry:
    issues.update(
        ledger,
        providers.from_cells(cells),
        _at(19, 0),
        live=providers.grid_checks(cells),
    )
    [e] = ledger.values()
    return e


@pytest.mark.parametrize("status", ["pass", "skip"])
def test_a_grid_issue_closes_once_the_grid_no_longer_shows_it(status: str) -> None:
    ledger = _ledger("scheduler", f"{JOB} never ran (slot 00:07)")
    yesterday = Cell("scheduler", DAY - dt.timedelta(days=1), "pass")
    e = _again(ledger, [yesterday, Cell("scheduler", DAY, status)])
    assert (e.state, e.closed_by) == ("quiet", "gone from the check")


def test_a_grid_issue_stays_open_while_missing_or_with_no_evidence() -> None:
    why = f"{JOB} never ran (slot 00:07)"
    still = [Cell("scheduler", DAY, "fail", why)]
    assert _again(_ledger("scheduler", why), still).state == "open"
    # no history could be read: every day is a skip, which proves nothing
    blind = [Cell("scheduler", DAY, "skip", "the Mac was off")]
    assert _again(_ledger("scheduler", why), blind).state == "open"


def test_ok_runs_are_formatted_once_per_feature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oks = {"study-sites": [_at(1, n) for n in range(50)]}
    ledger = {
        str(n): Entry(str(n), "study-sites", "x", "t", last="2026-12-29T02:00:00")
        for n in range(20)
    }
    calls: list[dt.datetime] = []
    real = issues._stamp
    monkeypatch.setattr(issues, "_stamp", lambda t: calls.append(t) or real(t))
    issues._verify(ledger, [], _at(19, 0), oks, set(), {})
    runs = [t for t in calls if t.hour == 1]
    assert len(runs) == 50  # it was 50 for each of the 20 issues
