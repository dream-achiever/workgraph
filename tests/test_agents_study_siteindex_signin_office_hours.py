# SPDX-License-Identifier: Apache-2.0
"""The site sign-in reminder never goes out in office hours (you cannot sign
in at work) and does not use up the day's one: it goes out after them."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import hours
from workgraph.agents.study import siteindex_run
from workgraph.agents.study import siteindex_signin_job as sjob

DAY = dt.date(2026, 12, 15)  # a Tuesday
AT = dt.datetime.combine
OFFICE = hours.Hours("09:00", "17:30", ("mon", "tue", "wed", "thu", "fri"))


def _paths(tmp_path: Path) -> HubPaths:
    p = HubPaths(tmp_path)
    hours.save(p, OFFICE)
    return p


@pytest.fixture
def real_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    # conftest turns the hold off for every other test; use the real one
    monkeypatch.setattr(
        siteindex_run,
        "reminder_held",
        lambda paths, now: sjob.at_work(paths, now),
    )


def _remind(paths: HubPaths, when: dt.datetime, posted: list[Any]) -> int:
    return siteindex_run.remind(
        paths,
        when.date(),
        post=lambda items: posted.extend(items) or 1,
        waiting=["a.dev", "b.dev"],
        now=when,
    )


def test_held_in_office_hours_sent_after(tmp_path: Path, real_hold: None) -> None:
    paths = _paths(tmp_path)
    posted: list[Any] = []
    assert sjob.at_work(paths, AT(DAY, dt.time(10, 0)))  # 09:00-17:30
    assert _remind(paths, AT(DAY, dt.time(10, 0)), posted) == 2
    assert posted == []  # held, and the day is not used up
    assert _remind(paths, AT(DAY, dt.time(17, 29)), posted) == 2 and posted == []
    assert _remind(paths, AT(DAY, dt.time(17, 31)), posted) == 2
    assert len(posted) == 1  # out after office hours
    assert _remind(paths, AT(DAY, dt.time(21, 0)), posted) == 2
    assert len(posted) == 1  # still once a day


def test_early_morning_and_weekend_go_out(tmp_path: Path, real_hold: None) -> None:
    paths = _paths(tmp_path)
    posted: list[Any] = []
    assert _remind(paths, AT(DAY, dt.time(8, 30)), posted) == 2
    assert len(posted) == 1
    sat = dt.date(2026, 12, 19)
    assert not sjob.at_work(paths, AT(sat, dt.time(11, 0)))
