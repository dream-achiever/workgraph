# SPDX-License-Identifier: Apache-2.0
"""A model job held back by closed model hours (work-from-home day, holiday,
outside the hours) records a ``model-hours`` deferral, once per day and
reason, so status and health show today's reason (2026-12-25: evolve last ran
12-22, yet both still said "deferred: ac-power: on battery at 2026-12-08")."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import status
from workgraph.agents.hub import holidays
from workgraph.agents.localmodels import hours, wfh
from workgraph.agents.schedule import conditions, runner
from workgraph.agents.schedule.model import Job, Step, load_state, save_jobs

WFH_DAY = dt.datetime(2026, 12, 23, 10, 0)  # a Wednesday
HOLIDAY = dt.datetime(2026, 12, 25, 10, 0)  # a Friday
OFFICE_DAY = dt.datetime(2026, 12, 22, 10, 0)  # a Tuesday
EVENING = dt.datetime(2026, 12, 22, 20, 0)


@pytest.fixture
def hub2(hub: HubPaths) -> HubPaths:
    hours.save(hub, hours.Hours(start="09:00", end="17:30"))
    wfh.save(hub, wfh.Wfh().mark(WFH_DAY.date(), True), today=OFFICE_DAY.date())
    holidays.save(
        hub, holidays.Holidays(dates=("2026-12-25",)), today=OFFICE_DAY.date()
    )
    return hub


def _env(now: list[dt.datetime], ac: bool = True) -> tuple[runner.Env, list[list[str]]]:
    calls: list[list[str]] = []

    def step(argv: list[str], timeout: int, log: Any) -> runner.StepResult:
        calls.append(argv)
        return runner.StepResult(argv, 0, 0.1)

    env = runner.Env(
        probes=conditions.Probes(
            routes=lambda: "default 192.168.1.1 UGScg en0\n",
            tcp=lambda h, p: "",
            command=lambda argv: 0,
            power=lambda: (ac, False),
            idle=lambda: 600.0,
        ),
        step=step,
        now=lambda: now[0],
        sleep=lambda s: None,
        notify=lambda t, m: True,
        boot_time=lambda: "boot-1",
        net_fingerprint=lambda: "net-1",
        office_open=lambda p, n: True,
    )
    return env, calls


def _jobs(hub: HubPaths, **kw: Any) -> None:
    save_jobs(
        hub,
        {
            "evolve": Job(
                "evolve",
                [Step(["true"])],
                at=["09:30"],
                models=True,
                notify="never",
                **kw,
            ),
            "plain": Job("plain", [Step(["true"])], at=["09:30"], notify="never"),
        },
    )


def _history(hub: HubPaths) -> list[dict[str, Any]]:
    path = runner.history_file(hub)
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln]


def _evolve_rows(hub: HubPaths) -> list[dict[str, Any]]:
    return [r for r in _history(hub) if r["job"] == "evolve"]


@pytest.mark.parametrize(
    ("when", "want"),
    [
        (WFH_DAY, "model-hours: work from home on Wed 2026-12-23"),
        (HOLIDAY, "model-hours: "),
        (EVENING, "model-hours: outside model hours (09:00-17:30 mon-fri; next "),
    ],
)
def test_a_due_model_job_in_closed_hours_records_why(
    hub2: HubPaths, when: dt.datetime, want: str
) -> None:
    _jobs(hub2)
    now = [when]
    env, calls = _env(now)
    runner.dispatch(hub2, env=env)
    assert ["true"] in calls  # the plain job ran
    rows = _evolve_rows(hub2)
    assert len(rows) == 1 and rows[0]["status"] == "deferred"
    assert rows[0]["deferred"][0].startswith(want)
    js = load_state(hub2)["jobs"]["evolve"]
    assert js["last_skip_reason"] == rows[0]["deferred"][0]
    assert js["last_skip_at"] == when.isoformat(timespec="seconds")
    # the due logic is untouched: no last_deferred, no attempt
    assert "last_deferred" not in js and "last_attempt" not in js
    assert not runner.report_file(hub2, "evolve").exists()


def test_holiday_reason_names_the_day(hub2: HubPaths) -> None:
    _jobs(hub2)
    runner.dispatch(hub2, env=_env([HOLIDAY])[0])
    why = _evolve_rows(hub2)[0]["deferred"][0]
    assert why == f"model-hours: {holidays.reason(hub2, HOLIDAY.date())}"


def test_once_per_day_and_reason(hub2: HubPaths) -> None:
    _jobs(hub2)
    now = [WFH_DAY]
    env, _ = _env(now)
    for minutes in range(0, 60, 5):  # a tick every 5 minutes
        now[0] = WFH_DAY + dt.timedelta(minutes=minutes)
        runner.dispatch(hub2, env=env)
    assert len(_evolve_rows(hub2)) == 1
    now[0] = HOLIDAY  # a new day: one more row
    runner.dispatch(hub2, env=env)
    assert len(_evolve_rows(hub2)) == 2


def test_a_job_not_due_records_nothing(hub2: HubPaths) -> None:
    _jobs(hub2)
    runner.dispatch(hub2, env=_env([WFH_DAY.replace(hour=8)])[0])  # before 09:30
    assert _evolve_rows(hub2) == []
    save_jobs(
        hub2,
        {
            "evolve": Job(
                "evolve", [Step(["true"])], at=["09:30"], models=True, enabled=False
            )
        },
    )
    runner.dispatch(hub2, env=_env([WFH_DAY])[0])
    assert _evolve_rows(hub2) == []


def test_after_closed_days_the_missed_slot_still_catches_up(hub2: HubPaths) -> None:
    _jobs(hub2)
    runner.dispatch(hub2, env=_env([OFFICE_DAY])[0])  # an earlier real run
    runner.dispatch(hub2, env=_env([WFH_DAY])[0])
    nxt = dt.datetime(2026, 12, 28, 9, 5)  # Monday, inside the hours
    env, _ = _env([nxt])
    out = runner.dispatch(hub2, env=env)
    ran = [r for r in out["runs"] if r["job"] == "evolve"]
    assert ran and ran[0]["status"] == "ok"
    assert "caught up" in ran[0]["reason"]


def test_ac_power_deferral_is_kept(hub2: HubPaths) -> None:
    _jobs(hub2, requires=["ac-power"])
    env, _ = _env([OFFICE_DAY], ac=False)
    runner.dispatch(hub2, env=env)
    rows = _evolve_rows(hub2)
    assert rows[-1]["status"] == "deferred"
    assert rows[-1]["deferred"][0].startswith("ac-power")
    js = load_state(hub2)["jobs"]["evolve"]
    assert js["last_deferred"] == js["last_skip_at"]
    assert js["last_skip_reason"].startswith("ac-power")


def test_health_shows_the_closed_hours_reason_over_an_old_ac_power_one(
    hub2: HubPaths,
) -> None:
    _jobs(hub2, requires=["ac-power"])
    env, _ = _env([dt.datetime(2026, 12, 8, 9, 40)], ac=False)
    runner.dispatch(hub2, env=env)
    env, _ = _env([dt.datetime(2026, 12, 22, 9, 40)])
    runner.dispatch(hub2, env=env)  # ran ok
    runner.dispatch(hub2, env=_env([WFH_DAY])[0])
    st = status.build(hub2, now=dt.datetime(2026, 12, 23, 13, 0))
    row = next(r for r in st.rows if r.feature == "evolve")
    line = next(
        ln for ln in status.render_table(st).splitlines() if ln.startswith("evolve")
    )
    assert "deferred: model-hours: work from home on Wed 2026-12-23" in line
    assert "at 2026-12-23 10:00" in line and "ac-power" not in line
    assert row.state != "idle"
    # it ran ok in the window: no "never ran" finding
    assert not [f for f in row.found if f.name == "never-ok"]


def test_never_ok_ignores_a_job_that_ran_but_did_not_pass() -> None:
    row = status.Row("evolve")
    at = dt.datetime(2026, 12, 23, 10, 0)
    runs = [
        status.Run(job="evolve", status="incomplete", start=at, seconds=1.0),
        status.Run(
            job="evolve",
            status="deferred",
            start=at,
            seconds=0.0,
            deferred=["model-hours: a work-from-home day"],
        ),
    ]
    status._runs(row, runs)
    assert status._never_ok(row, runs) is None
    only = [runs[1]]
    fresh = status.Row("evolve")
    status._runs(fresh, only)
    found = status._never_ok(fresh, only)
    assert found is not None and found.sig == "deferred: model-hours"
