# SPDX-License-Identifier: Apache-2.0
"""Holidays: no local-model work at all on them, like a WFH day."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import holidays, hours, wfh

ALL = hours.Hours("09:00", "17:30", ("mon", "tue", "wed", "thu", "fri"), "all")
DIWALI = dt.date(2026, 11, 8)  # a Sunday
HOLI = dt.date(2026, 3, 4)  # a Wednesday
XMAS = dt.date(2026, 12, 25)  # a Friday
WED = dt.date(2026, 11, 25)  # a working Wednesday


def at(day: dt.date, hhmm: str) -> dt.datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m))


# ---- calendar -------------------------------------------------------------------
def test_india_calendar_has_fixed_and_moving_festivals() -> None:
    cal = holidays.Holidays(country="IN")
    assert cal.name(XMAS) == "Christmas"
    assert cal.name(HOLI) == "Holi"
    assert cal.name(DIWALI) == "Diwali"
    assert cal.name(dt.date(2027, 1, 26)) == "Republic Day"
    assert cal.name(dt.date(2026, 4, 3)) == "Good Friday"  # Easter 2026-04-05
    assert cal.name(dt.date(2027, 3, 26)) == "Good Friday"  # Easter 2027-03-28
    assert not cal.on(WED)


def test_yearly_dates_and_work_overrides() -> None:
    cal = holidays.Holidays(country="IN", yearly=("01-01",), dates=("2026-12-31",))
    assert cal.on(dt.date(2027, 1, 1)) and cal.on(dt.date(2026, 12, 31))
    worked = cal.mark(XMAS, False)
    assert not worked.on(XMAS) and worked.on(dt.date(2027, 12, 25))
    assert worked.mark(XMAS, True).on(XMAS)
    assert cal.mark(WED, True).on(WED)
    assert not cal.mark(dt.date(2026, 12, 31), False).on(dt.date(2026, 12, 31))


def test_no_config_means_no_holidays(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    cfg = holidays.load(paths)
    assert not cfg.configured and not cfg.on(XMAS)
    assert holidays.reason(paths, XMAS) == ""
    assert not hours.gated(paths)
    assert hours.allowed(paths, at(XMAS, "12:00"))


@pytest.mark.parametrize(
    "raw", [{"yearly": ["13-01"]}, {"dates": ["25-12-2026"]}, {"work": ["x"]}]
)
def test_bad_holidays_are_refused_but_never_break_a_job(
    tmp_path: Path, raw: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        holidays.from_raw(raw)
    paths = HubPaths(tmp_path)
    (paths.agents_dir).mkdir(parents=True, exist_ok=True)
    (paths.agents_dir / "models.json").write_text(json.dumps({"holidays": raw}))
    assert holidays.load_safe(paths) == holidays.Holidays()


def test_save_prunes_past_dates_and_keeps_other_settings(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    hours.save(paths, ALL)
    wfh.save(paths, wfh.Wfh(dates=("2026-11-26",)), today=WED)
    cfg = holidays.Holidays("IN", ("01-01",), ("2026-11-01", "2026-12-31"))
    assert holidays.save(paths, cfg, today=WED).dates == ("2026-12-31",)
    data = json.loads((paths.agents_dir / "models.json").read_text())
    assert data["hours"]["applies_to"] == "all"
    assert data["wfh"] == {"dates": ["2026-11-26"]}
    assert data["holidays"] == {
        "country": "IN",
        "yearly": ["01-01"],
        "dates": ["2026-12-31"],
    }


# ---- the gate -------------------------------------------------------------------
def test_holiday_blocks_typed_and_background_work_in_office_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    holidays.save(paths, holidays.Holidays(country="IN"), today=WED)
    assert hours.gated(paths)  # typed commands are checked too
    noon = at(XMAS, "12:00")
    assert not hours.allowed(paths, noon)
    assert hours.closed_reason(paths, noon).startswith("holiday on Fri 2026-12-25")
    assert "Christmas" in hours.day_off(paths, XMAS)
    monkeypatch.setenv(hours.BACKGROUND_ENV, "1")
    assert not hours.allowed(paths, noon)
    assert hours.allowed(paths, at(dt.date(2026, 12, 24), "12:00"))


def test_wfh_reason_comes_before_holiday(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    holidays.save(paths, holidays.Holidays(country="IN"), today=WED)
    wfh.save(paths, wfh.Wfh(dates=("2026-12-25",)), today=WED)
    assert hours.day_off(paths, XMAS).startswith("work from home")


def test_every_day_off_check_sees_holidays(tmp_path: Path) -> None:
    from workgraph.agents import officequeue
    from workgraph.agents.career import cli_leads
    from workgraph.agents.localmodels import reranker
    from workgraph.agents.schedule import runner

    paths = HubPaths(tmp_path)
    hours.save(paths, ALL)
    holidays.save(paths, holidays.Holidays(country="IN"), today=WED)
    noon = at(XMAS, "12:00")
    assert officequeue.office_open(paths, noon).startswith("holiday")
    assert reranker.may_run(paths, noon).startswith("holiday")
    assert not cli_leads.models_open(paths, noon)
    assert not runner._models_open(paths, noon)
    # a normal working day is unchanged
    assert officequeue.office_open(paths, at(WED, "12:00")) == ""
    assert cli_leads.models_open(paths, at(WED, "12:00"))
    assert runner._models_open(paths, at(WED, "12:00"))


def test_make_runtime_gates_when_holidays_configured(tmp_path: Path) -> None:
    from workgraph.agents.localmodels import backend

    paths = HubPaths(tmp_path)
    assert not isinstance(backend.make_runtime(paths), backend.HoursGate)
    holidays.save(paths, holidays.Holidays(yearly=("01-01",)), today=WED)
    assert isinstance(backend.make_runtime(paths), backend.HoursGate)


# ---- CLI ------------------------------------------------------------------------
def _run(paths: HubPaths, command: str, **kw: Any) -> int:
    from workgraph.agents.localmodels.cli import cmd_models

    base: dict[str, Any] = {"models_command": command, "json": False}
    if command == "hours":
        base |= {"start": None, "end": None, "days": None, "any_time": False}
        base["applies_to"] = None
    else:
        base |= {"action": None, "date": None, "country": None, "yearly": None}
    return cmd_models(argparse.Namespace(**(base | kw)), paths)


def test_cli_holidays(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths = HubPaths(tmp_path)
    day = dt.date.today() + dt.timedelta(days=3)
    # a day that is not already off: on 2026-12-22 today+3 was Christmas
    while holidays.builtin_name("IN", day) or day.strftime("%m-%d") == "01-01":
        day += dt.timedelta(days=1)
    future = day.isoformat()
    assert _run(paths, "holidays", country="in", yearly="01-01") == 0
    out = capsys.readouterr().out
    assert "IN calendar" in out and "every year on 01-01" in out
    assert _run(paths, "holidays", action="off", date=future) == 0
    assert "local models are off" in capsys.readouterr().out
    assert future in holidays.load(paths).dates
    assert _run(paths, "holidays", action="work", date=future) == 0
    assert future not in holidays.load(paths).dates
    assert _run(paths, "holidays", yearly="13-40") == 2
    assert _run(paths, "holidays", date="tomorrow") == 2
    assert _run(paths, "holidays", json=True) == 0
    data = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert data["country"] == "IN" and isinstance(data["upcoming"], list)
    assert _run(paths, "holidays", country="none", yearly="none") == 0
    assert not holidays.load(paths).configured


def test_hours_json_is_closed_on_a_holiday(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    assert _run(paths, "holidays", action="off") == 0  # today
    capsys.readouterr()
    assert _run(paths, "hours", json=True) == 0
    data = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert data["open_now"] is False and data["holiday_today"] == "holiday"
    assert _run(paths, "hours") == 0
    assert "today is a holiday" in capsys.readouterr().out
