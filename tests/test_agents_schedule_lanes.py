# SPDX-License-Identifier: Apache-2.0
"""agents schedule: named lanes run while a long main-lane job holds the
machine (the site index ran about once an hour behind a 50-min model job,
2026-12-15)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import conditions, runner
from workgraph.agents.schedule.model import Job, Step, load_jobs, save_jobs
from workgraph.agents.study import siteindex_run

T0 = dt.datetime(2026, 12, 15, 11, 31)  # a Tuesday, in office hours


class Clock:
    def __init__(self, now: dt.datetime) -> None:
        self.t = now

    def now(self) -> dt.datetime:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += dt.timedelta(seconds=s)


def make_env(clock: Clock) -> tuple[runner.Env, list[list[str]], None]:
    calls: list[list[str]] = []

    def step(argv: list[str], timeout: int, log: Path) -> runner.StepResult:
        calls.append(argv)
        return runner.StepResult(argv, 0, 0.1, "")

    env = runner.Env(
        probes=conditions.Probes(
            routes=lambda: "default 192.168.1.1 UGScg en0\n",
            tcp=lambda h, p: "",
            command=lambda argv: 0,
            power=lambda: (True, False),
            idle=lambda: 600.0,
        ),
        step=step,
        now=clock.now,
        sleep=clock.sleep,
        notify=lambda t, m: True,
        boot_time=lambda: "boot-1",
        net_fingerprint=lambda: "net-1",
        installing=lambda: False,
        office_open=lambda p, n: False,
    )
    return env, calls, None


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def _jobs(paths: HubPaths) -> None:
    save_jobs(
        paths,
        {
            "long": Job("long", [Step(["long"], 3000)], every_minutes=30),
            "sites": Job(
                "sites", [Step(["sites"], 900)], every_minutes=10, lane="sites"
            ),
        },
    )


def test_lane_is_kept_and_main_jobs_store_no_lane(paths: HubPaths) -> None:
    _jobs(paths)
    jobs = load_jobs(paths)
    assert jobs["sites"].lane == "sites" and jobs["long"].lane == ""
    assert "lane" not in jobs["long"].to_json()  # other jobs' file unchanged


def test_a_model_job_or_a_bad_name_cannot_take_a_lane() -> None:
    with pytest.raises(ValueError, match="main lane"):
        Job("m", [Step(["m"])], every_minutes=5, models=True, lane="x").validate()
    with pytest.raises(ValueError, match="lane"):
        Job("m", [Step(["m"])], every_minutes=5, lane="Bad Lane").validate()


def test_tick_hands_lane_jobs_to_their_runner(paths: HubPaths) -> None:
    _jobs(paths)
    env, calls, _ = make_env(Clock(T0))
    started: list[tuple[str, set[str]]] = []
    env.start_lane = lambda p, lane, ev: started.append((lane, set(ev))) or True
    out = runner.dispatch(paths, env=env)
    assert [r["job"] for r in out["runs"]] == ["long"]  # main lane only
    assert out["lanes"] == ["sites"]
    assert started == [("sites", {"login"})]  # the tick's events go along
    assert ["sites"] not in calls


def test_lane_runs_while_the_main_lane_is_busy_then_stops(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _jobs(paths)
    clock = Clock(T0)
    env, calls, _ = make_env(clock)
    # the main lane is busy for three checks, then free
    busy = [True, True, True, False]
    monkeypatch.setattr(runner, "_machine_busy", lambda p: busy.pop(0))
    out = runner.run_lane(paths, "sites", {"login"}, env=env)
    # first pass, then every LANE_POLL_S: due again after 10 minutes
    assert out["status"] == "ok"
    assert calls.count(["sites"]) >= 1 and ["long"] not in calls
    assert clock.t - T0 == dt.timedelta(seconds=3 * runner.LANE_POLL_S)


def test_lane_runner_keeps_the_interval_while_main_is_busy(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _jobs(paths)
    clock = Clock(T0)
    env, calls, _ = make_env(clock)
    checks = iter([True] * 50 + [False])  # ~50 minutes of a long main job
    monkeypatch.setattr(runner, "_machine_busy", lambda p: next(checks))
    runner.run_lane(paths, "sites", set(), env=env)
    # every 10 minutes over ~51 minutes: 6 runs, not 1
    assert calls.count(["sites"]) == 6


def test_one_runner_per_lane(paths: HubPaths) -> None:
    _jobs(paths)
    env, calls, _ = make_env(Clock(T0))
    with runner.lane_lock(paths, "sites"):
        out = runner.run_lane(paths, "sites", set(), env=env)
    assert out == {"status": "busy", "lane": "sites", "runs": []}
    assert calls == []


def test_only_runs_a_lane_job_in_the_tick(paths: HubPaths) -> None:
    _jobs(paths)
    env, _calls, _ = make_env(Clock(T0))
    env.start_lane = lambda *a: pytest.fail("no runner for --only")
    out = runner.dispatch(paths, env=env, only="sites")
    assert [r["job"] for r in out["runs"]] == ["sites"]


def test_without_lanes_the_tick_is_unchanged(paths: HubPaths) -> None:
    save_jobs(paths, {"a": Job("a", [Step(["a"], 60)], every_minutes=10)})
    env, _calls, _ = make_env(Clock(T0))
    env.start_lane = lambda *a: pytest.fail("no lane, no runner")
    out = runner.dispatch(paths, env=env)
    assert [r["job"] for r in out["runs"]] == ["a"] and "lanes" not in out


def test_study_sites_job_has_its_own_lane() -> None:
    job = siteindex_run.schedule_job()
    job.validate()
    assert job.lane == "sites" and not job.models
    assert job.to_json()["lane"] == "sites"
