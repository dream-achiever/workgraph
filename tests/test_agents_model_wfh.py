# SPDX-License-Identifier: Apache-2.0
"""Work-from-home days and hours for all model work (ADR-0089)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import hours, wfh

OFFICE = hours.Hours("09:00", "17:30", ("mon", "tue", "wed", "thu", "fri"))
ALL = hours.Hours("09:00", "17:30", OFFICE.days, applies_to="all")
WED = dt.date(2026, 11, 25)  # a Wednesday
FRI = WED + dt.timedelta(days=2)


def at(day: dt.date, hhmm: str) -> dt.datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m))


# ---- WFH days -------------------------------------------------------------------
def test_wfh_days_dates_and_office_overrides() -> None:
    w = wfh.Wfh(days=("fri",), dates=("2026-11-25",))
    assert w.on(WED) and w.on(FRI)
    assert not w.on(WED + dt.timedelta(days=1))
    w = w.mark(FRI, False)  # in the office this Friday
    assert not w.on(FRI) and w.on(FRI + dt.timedelta(days=7))
    assert w.mark(FRI, True).on(FRI)
    assert not w.mark(WED, False).on(WED)
    assert w.label() == "every fri; on 2026-11-25; office on 2026-11-27"


def test_wfh_save_prunes_past_dates_and_keeps_other_settings(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    hours.save(paths, OFFICE)
    w = wfh.Wfh(dates=("2026-11-20", "2026-11-26"))
    assert wfh.save(paths, w, today=WED).dates == ("2026-11-26",)
    data = json.loads((paths.agents_dir / "models.json").read_text())
    assert data["hours"]["from"] == "09:00"
    assert data["wfh"] == {"dates": ["2026-11-26"]}
    wfh.save(paths, wfh.Wfh(), today=WED)
    assert "wfh" not in json.loads((paths.agents_dir / "models.json").read_text())


@pytest.mark.parametrize(
    "raw", [{"days": ["funday"]}, {"dates": ["28-11-2026"]}, {"office": ["x"]}]
)
def test_bad_wfh_is_refused_but_never_breaks_a_job(
    tmp_path: Path, raw: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        wfh.from_raw(raw)
    paths = HubPaths(tmp_path)
    f = paths.agents_dir / "models.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"wfh": raw}))
    assert not wfh.load_safe(paths).configured


# ---- the gate -------------------------------------------------------------------
def test_wfh_blocks_typed_and_background_work_in_office_hours(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    hours.save(paths, OFFICE)
    wfh.save(paths, wfh.Wfh(days=("wed",)), today=WED)
    noon = at(WED, "12:00")
    assert hours.gated(paths)
    assert not hours.allowed(paths, noon)  # typed command
    assert hours.closed_reason(paths, noon).startswith("work from home on Wed")
    hours.mark_background()
    assert not hours.allowed(paths, noon)
    assert hours.allowed(paths, at(WED + dt.timedelta(days=1), "12:00"))


def test_hours_for_all_work_hold_typed_commands(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    hours.save(paths, ALL)
    assert hours.gated(paths)
    assert not hours.allowed(paths, at(WED, "20:00"))
    assert not hours.allowed(paths, at(WED + dt.timedelta(days=3), "11:00"))  # Sat
    assert hours.allowed(paths, at(WED, "10:00"))
    assert hours.load(paths).applies_to == "all"
    assert (
        json.loads((paths.agents_dir / "models.json").read_text())["hours"][
            "applies_to"
        ]
        == "all"
    )


def test_defaults_change_nothing_for_typed_commands(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    assert not hours.gated(paths)
    hours.save(paths, OFFICE)
    assert not hours.gated(paths)
    assert hours.allowed(paths, at(WED, "20:00"))
    assert "applies_to" not in OFFICE.to_json()


def test_bad_applies_to_is_refused() -> None:
    with pytest.raises(ValueError):
        hours.from_raw({"from": "09:00", "to": "17:30", "applies_to": "some"})


def test_make_runtime_gates_typed_work_when_configured(tmp_path: Path) -> None:
    from workgraph.agents.localmodels import backend

    paths = HubPaths(tmp_path)
    assert not isinstance(backend.make_runtime(paths), backend.HoursGate)
    wfh.save(paths, wfh.Wfh(days=("fri",)), today=WED)
    assert isinstance(backend.make_runtime(paths), backend.HoursGate)


# ---- CLI ------------------------------------------------------------------------
def _run(paths: HubPaths, command: str, **kw: Any) -> int:
    from workgraph.agents.localmodels.cli import cmd_models

    base: dict[str, Any] = {"models_command": command, "json": False}
    if command == "hours":
        base |= {"start": None, "end": None, "days": None, "any_time": False}
        base["applies_to"] = None
    else:
        base |= {"action": None, "date": None, "days": None}
    ns = argparse.Namespace(**(base | kw))
    return cmd_models(ns, paths)


def test_cli_wfh(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths = HubPaths(tmp_path)
    future = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    assert _run(paths, "wfh", action="on", date=future) == 0
    out = capsys.readouterr().out
    assert f"on {future}" in out and "WFH: local models are off" in out
    assert _run(paths, "wfh", days="mon,fri") == 0
    assert "every mon,fri" in capsys.readouterr().out
    assert _run(paths, "wfh", action="off", date=future) == 0
    assert future not in json.dumps(wfh.load(paths).dates)
    assert _run(paths, "wfh", days="funday") == 2
    assert _run(paths, "wfh", date="tomorrow") == 2
    assert _run(paths, "wfh", days="none") == 0
    assert _run(paths, "wfh", json=True) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["wfh_today"] is False


def test_cli_hours_applies_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    assert _run(paths, "hours", start="09:00", end="17:30", applies_to="all") == 0
    assert "all local-model work" in capsys.readouterr().out
    assert _run(paths, "hours", days="mon,tue") == 0  # keeps applies_to
    assert hours.load(paths).applies_to == "all"
    assert _run(paths, "hours", json=True) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["applies_to"] == "all"
    assert _run(paths, "hours", applies_to="background") == 0
    assert hours.load(paths).applies_to == "background"


def test_hours_json_is_closed_on_a_wfh_day(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    assert _run(paths, "wfh", action="on") == 0  # today
    capsys.readouterr()
    assert _run(paths, "hours", json=True) == 0  # any time, but WFH today
    data = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert data["open_now"] is False and data["wfh_today"] is True
    assert _run(paths, "hours") == 0
    assert "work-from-home day" in capsys.readouterr().out
