# SPDX-License-Identifier: Apache-2.0
"""Liveness: interval jobs that stop running, and a silent scheduler."""

from __future__ import annotations

import datetime as dt
import json

from workgraph.agents.context import HubPaths
from workgraph.agents.health import checks, liveness
from workgraph.agents.health.evidence import Run
from workgraph.agents.schedule.model import Job, Step

DAY = dt.date(2026, 12, 16)


def _at(hh: int, mm: int = 0, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hh, mm))


def _job(name: str, every: int = 0, **kw) -> Job:  # type: ignore[no-untyped-def]
    return Job(name, [Step(["true"])], every_minutes=every, **kw)


def _every(job: str, every: int, start: dt.datetime, hours: int) -> list[Run]:
    """A job running on its interval for ``hours`` from ``start``."""
    out, t = [], start
    while t < start + dt.timedelta(hours=hours):
        out.append(Run(job, "ok", t, 2, reason=f"every {every} min"))
        t += dt.timedelta(minutes=every)
    return out


JOBS = {
    "watch": _job("watch", 60),
    "runcfg": _job("runcfg", 5),
}


def test_a_job_that_stops_while_others_tick_is_stopped() -> None:
    runs = _every("watch", 60, _at(8), 2) + _every("runcfg", 5, _at(8), 8)
    out = liveness.stopped(runs, JOBS)
    assert len(out) == 1
    assert out[0].startswith("watch stopped running (every 60 min): no run after")
    assert "12-16 09:00" in out[0]


def test_a_job_that_keeps_running_is_not_stopped() -> None:
    runs = _every("watch", 60, _at(8), 8) + _every("runcfg", 5, _at(8), 8)
    assert liveness.stopped(runs, JOBS) == []


def test_a_sleeping_mac_is_not_a_stop() -> None:
    # nothing at all ran 09:00-17:00: asleep, not stopped
    runs = (
        _every("watch", 60, _at(8), 1)
        + _every("runcfg", 5, _at(8), 1)
        + _every("watch", 60, _at(17), 1)
        + _every("runcfg", 5, _at(17), 1)
    )
    assert liveness.stopped(runs, JOBS) == []


def test_a_catch_up_tick_or_dark_wake_is_not_a_stop() -> None:
    # real 2026-12-16: after a night asleep, others ran from 09:00 and the
    # 15-min job's turn came at 09:25 in the same long tick
    jobs = {"vpn": _job("vpn", 15), "runcfg": _job("runcfg", 5)}
    runs = [
        Run("vpn", "deferred", _at(0, 51), 25, reason="event network-change"),
        Run("runcfg", "ok", _at(0, 52), 2, reason="every 5 min"),  # dark wake
        Run("runcfg", "ok", _at(9, 0), 23, reason="every 5 min"),
        Run("runcfg", "ok", _at(9, 17), 23, reason="every 5 min"),
        Run("vpn", "ok", _at(9, 25), 2, reason="retry: network back"),
    ]
    assert liveness.stopped(runs, jobs) == []


def test_events_and_slots_of_others_do_not_prove_ticks() -> None:
    # only interval runs of others prove regular ticks
    runs = _every("watch", 60, _at(8), 1) + [
        Run("brew", "ok", _at(h), 1, reason="event wake") for h in range(10, 20)
    ]
    jobs = dict(JOBS, brew=_job("brew", at=["09:00"]))
    assert liveness.stopped(runs, jobs) == []


def test_the_interval_in_force_then_is_used() -> None:
    # real 2026-12-15: study-sites-alive ran daily ("every 1440 min") before
    # it went hourly; a day without it was not a stop
    jobs = {"alive": _job("alive", 60), "runcfg": _job("runcfg", 5)}
    runs = [
        Run(
            "alive",
            "ok",
            _at(21, 16, DAY - dt.timedelta(days=1)),
            2,
            reason="every 1440 min",
        ),
        Run("alive", "ok", _at(22, 6), 2, reason="every 1440 min"),
        *_every("runcfg", 5, _at(8), 12),
    ]
    assert liveness.stopped(runs, jobs) == []


def test_model_quiet_at_disabled_and_other_lane_jobs_are_left_out() -> None:
    jobs = {
        "office": _job("office", 30, models=True),
        "night": _job("night", 60, quiet_hours=True),
        "slot": _job("slot", 60, at=["09:00"]),
        "off": _job("off", 60, enabled=False),
        "sites": _job("sites", 10, lane="net"),
        "runcfg": _job("runcfg", 5),
    }
    runs = [Run(n, "ok", _at(7), 2, reason="every 60 min") for n in jobs]
    runs += _every("runcfg", 5, _at(8), 8)
    assert liveness.stopped(runs, jobs) == []
    # the same lane does count
    jobs["runcfg"] = _job("runcfg", 5, lane="net")
    assert [x.split()[0] for x in liveness.stopped(runs, jobs)] == ["sites"]


def test_manual_runs_are_not_ticks() -> None:
    runs = _every("watch", 60, _at(8), 1) + [
        Run("runcfg", "ok", _at(h), 1, reason="manual") for h in range(10, 20)
    ]
    assert liveness.stopped(runs, JOBS) == []


def test_day_filter_and_open_only() -> None:
    runs = (
        _every("watch", 60, _at(8), 1)
        + _every("runcfg", 5, _at(8), 10)
        + _every("watch", 60, _at(17), 1)
    )
    assert liveness.stopped(runs, JOBS, DAY)
    assert liveness.stopped(runs, JOBS, DAY + dt.timedelta(days=1)) == []
    assert "back at 12-16 17:00" in liveness.stopped(runs, JOBS)[0]
    assert liveness.stopped(runs, JOBS, open_only=True) == []


def test_silent_needs_a_long_awake_mac() -> None:
    runs = _every("runcfg", 5, _at(8), 1)
    now = _at(14)
    assert "started no job since 12-16 08:55" in liveness.silent(
        runs, JOBS, now, _at(7)
    )
    assert liveness.silent(runs, JOBS, now, _at(13)) == ""  # just woke
    assert liveness.silent(runs, JOBS, now, None) == ""  # unknown
    assert liveness.silent(runs, JOBS, _at(10), _at(7)) == ""  # ticked lately
    assert liveness.silent([], JOBS, now, _at(7)) == ""  # nothing to compare
    daily = {"d": _job("d", 1440)}
    assert liveness.silent(runs, daily, now, _at(7)) == ""  # no frequent job


def test_scheduler_cell_fails_on_a_stopped_job(tmp_path) -> None:  # type: ignore[no-untyped-def]
    runs = _every("watch", 60, _at(8), 2) + _every("runcfg", 5, _at(8), 8)
    ctx = checks.Ctx(
        paths=HubPaths(home=tmp_path),
        now=_at(23),
        runs=runs,
        blocks=[],
        jobs=JOBS,
        office=lambda d: "",
        close=None,
        gate={},
    )
    cell = checks.scheduler(ctx, DAY)
    assert cell.status == "fail"
    assert any(n.startswith("watch stopped running") for n in cell.notes)


def _hub(tmp_path, runs: list[Run]) -> HubPaths:  # type: ignore[no-untyped-def]
    paths = HubPaths(home=tmp_path)
    folder = paths.agents_dir / "schedule"
    folder.mkdir(parents=True)
    rows = [
        {
            "job": r.job,
            "status": r.status,
            "started": r.start.isoformat(),
            "seconds": r.seconds,
            "reason": r.reason,
        }
        for r in runs
    ]
    (folder / "history.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )
    return paths


def test_session_lines(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(liveness, "awake_since", lambda: _at(7))
    monkeypatch.setattr("workgraph.agents.schedule.model.load_jobs", lambda paths: JOBS)
    # still stopped now -> told
    paths = _hub(
        tmp_path / "a", _every("watch", 60, _at(8), 1) + _every("runcfg", 5, _at(8), 6)
    )
    lines = liveness.session_lines(paths, now=_at(14, 1))
    assert lines == [
        "1 interval job(s) stopped running: watch "
        "(`workgraph agents schedule status NAME`)"
    ]
    # the scheduler itself went quiet -> that, not the jobs
    lines = liveness.session_lines(paths, now=_at(20))
    assert lines[0].startswith("the scheduler started no job since 12-16 13:55")
    # running again -> nothing
    paths = _hub(
        tmp_path / "b", _every("watch", 60, _at(8), 6) + _every("runcfg", 5, _at(8), 6)
    )
    assert liveness.session_lines(paths, now=_at(14, 1)) == []


def test_session_lines_without_jobs(tmp_path) -> None:  # type: ignore[no-untyped-def]
    assert liveness.session_lines(HubPaths(home=tmp_path)) == []
