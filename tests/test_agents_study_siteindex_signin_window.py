# SPDX-License-Identifier: Apache-2.0
"""``site_signin_window`` off-hours: the scheduled run may start workgraph's
study Chrome to open sign-in pages outside office hours on working days
(office or work-from-home) and any time on weekends and holidays. The default
``never`` keeps the old rule: only into a study window you opened."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex_online import SITES, Calls, _cfg, _step
from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import holidays, hours, wfh
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_signin_job as sjob

OFFICE = hours.Hours("09:00", "17:30", ("mon", "tue", "wed", "thu", "fri"))
WED = dt.date(2026, 11, 25)  # a Wednesday
SAT = WED + dt.timedelta(days=3)


def at(day: dt.date, hhmm: str) -> dt.datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m))


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    p = HubPaths(tmp_path)
    hours.save(p, OFFICE)
    return p


OFF = _cfg(site_signin_window="off-hours")


@pytest.mark.parametrize(
    ("when", "ok"),
    [
        (at(WED, "10:00"), False),  # office hours
        (at(WED, "08:59"), True),  # before office
        (at(WED, "19:00"), True),  # after office
        (at(SAT, "11:00"), True),  # weekend: any time
    ],
)
def test_off_hours_window_on_an_office_day_and_the_weekend(
    paths: HubPaths, when: dt.datetime, ok: bool
) -> None:
    why = sjob.start_window(paths, OFF, when)
    assert (why == "") is ok
    if not ok:
        assert "office hours" in why


def test_wfh_day_opens_outside_office_hours_only(paths: HubPaths) -> None:
    wfh.save(paths, wfh.Wfh(dates=(WED.isoformat(),)), today=WED)
    assert sjob.start_window(paths, OFF, at(WED, "10:00")).startswith("office hours")
    assert sjob.start_window(paths, OFF, at(WED, "18:00")) == ""


def test_holiday_any_time(paths: HubPaths) -> None:
    holidays.save(paths, holidays.Holidays(dates=(WED.isoformat(),)), today=WED)
    assert sjob.start_window(paths, OFF, at(WED, "10:00")) == ""


def test_never_is_the_default(paths: HubPaths) -> None:
    assert cfgmod.StudyConfig().site_signin_window == "never"
    assert sjob.start_window(paths, _cfg(), at(SAT, "11:00")) != ""


def test_config_keeps_the_choice_and_drops_bad_values(tmp_path: Path) -> None:
    p = HubPaths(tmp_path)
    cfg = cfgmod.load(p)
    cfg.site_signin_window = "off-hours"
    cfgmod.save(p, cfg)
    assert cfgmod.load(p).site_signin_window == "off-hours"
    cfg.site_signin_window = "always"
    cfgmod.save(p, cfg)
    assert cfgmod.load(p).site_signin_window == "never"


def test_step_starts_the_study_window_off_hours(paths: HubPaths) -> None:
    c = Calls({"a.example.com": "signed"})
    out = _step(paths, c, OFF, window_open=lambda: False, now=at(WED, "19:00"))
    assert out["opened"] == ["b.example.com", "manual.example.com", "paid.example.com"]
    assert "waiting" not in out


def test_step_waits_in_office_hours_and_with_never(paths: HubPaths) -> None:
    for cfg, now in ((OFF, at(WED, "10:00")), (_cfg(), at(SAT, "11:00"))):
        c = Calls({"a.example.com": "signed"})
        logs: list[str] = []
        kw: dict[str, Any] = {"window_open": lambda: False, "now": now}
        out = _step(paths, c, cfg, log=logs.append, **kw)
        assert c.opened == [] and out["opened"] == []
        assert out["waiting"] and len(SITES) - 1 == len(out["waiting"])
        assert any("study site signin --open" in m for m in logs)
