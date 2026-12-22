# SPDX-License-Identifier: Apache-2.0
"""The next opening of the model hours skips work-from-home days and
holidays (2026-12-17: "closed; opens Thu 09:00" on a WFH Thursday)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import hours, wfh

OFFICE = hours.Hours("09:00", "17:30", ("mon", "tue", "wed", "thu", "fri"))
THU = dt.date(2026, 12, 17)  # a Thursday


def at(day: dt.date, hhmm: str) -> dt.datetime:
    h, m = hhmm.split(":")
    return dt.datetime.combine(day, dt.time(int(h), int(m)))


def _wfh(paths: HubPaths, *days: dt.date) -> None:
    cfg = wfh.Wfh()
    for d in days:
        cfg = cfg.mark(d, True)
    wfh.save(paths, cfg, today=THU)


def test_next_open_skips_wfh_days(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    fri, mon = THU + dt.timedelta(days=1), THU + dt.timedelta(days=4)
    # no day off: same as the hours alone
    assert hours.next_open(paths, at(THU, "07:00"), OFFICE) == at(THU, "09:00")
    _wfh(paths, THU)
    assert OFFICE.next_open(at(THU, "07:00")) == at(THU, "09:00")  # hours alone
    assert hours.next_open(paths, at(THU, "07:00"), OFFICE) == at(fri, "09:00")
    assert hours.next_open(paths, at(THU, "10:00"), OFFICE) == at(fri, "09:00")
    _wfh(paths, THU, fri)  # Thursday and Friday off: the weekend has no hours
    assert hours.next_open(paths, at(THU, "07:00"), OFFICE) == at(mon, "09:00")


def test_next_open_on_a_working_day_is_unchanged(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _wfh(paths, THU + dt.timedelta(days=7))
    assert hours.next_open(paths, at(THU, "10:00"), OFFICE) == at(THU, "10:00")
    assert hours.next_open(paths, at(THU, "18:00"), OFFICE) == at(
        THU + dt.timedelta(days=1), "09:00"
    )
    assert hours.next_open(paths, at(THU, "10:00"), hours.Hours()) == at(THU, "10:00")


def test_next_open_gives_up_when_every_day_is_off(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    wfh.save(paths, wfh.Wfh(days=hours.WEEKDAYS), today=THU)
    assert hours.next_open(paths, at(THU, "07:00"), OFFICE) is None


def test_closed_reason_names_the_next_working_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    hours.save(paths, OFFICE)
    _wfh(paths, THU + dt.timedelta(days=1))  # Friday WFH
    monkeypatch.setenv(hours.BACKGROUND_ENV, "1")
    why = hours.closed_reason(paths, at(THU, "18:00"))
    assert why.endswith("; next Mon 09:00)"), why


def test_cli_on_a_wfh_day_is_closed_and_opens_the_next_day(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.localmodels.cli import cmd_models

    paths = HubPaths(tmp_path)
    every = hours.Hours("00:00", "23:59", hours.WEEKDAYS)
    hours.save(paths, every)
    today = dt.date.today()
    _wfh(paths, today)
    if dt.datetime.now().time() >= dt.time(23, 58):
        pytest.skip("too close to midnight")

    def run(as_json: bool) -> str:
        ns = argparse.Namespace(
            models_command="hours", start=None, end=None, days=None,
            any_time=False, json=as_json,
        )  # fmt: skip
        assert cmd_models(ns, paths) == 0
        return capsys.readouterr().out

    tomorrow = today + dt.timedelta(days=1)
    out = run(False)
    assert "open now" not in out
    assert f"closed; opens {tomorrow:%a} 00:00" in out
    data = json.loads(run(True).strip().splitlines()[-1])
    assert data["open_now"] is False and data["wfh_today"] is True
    assert data["next_open"] == f"{tomorrow.isoformat()}T00:00"


def test_opening_names_the_date_when_a_week_or_more_away() -> None:
    """2026-12-22 (Tue): "next Mon 09:00" meant Mon 2027-01-04, after eight
    work-from-home days; the message now says so. Near days stay short."""
    tue = dt.datetime(2026, 12, 22, 22, 0)
    assert hours.opening(dt.datetime(2026, 12, 28, 9, 0), tue) == "Mon 09:00"
    assert hours.opening(dt.datetime(2027, 1, 4, 9, 0), tue) == "Mon 2027-01-04 09:00"
