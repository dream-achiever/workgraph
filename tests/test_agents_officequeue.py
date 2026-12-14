# SPDX-License-Identifier: Apache-2.0
"""Commands that wait for the next office day (officequeue.py), and model jobs
that no longer start on a WFH day (schedule.runner._models_open)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents import officequeue as oq
from workgraph.agents import todo
from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import hours, wfh
from workgraph.agents.schedule import runner as sched_runner
from workgraph.agents.schedule.model import load_jobs

WFH_DAY = dt.datetime(2026, 12, 3, 10, 0)  # a Thursday
OFFICE_DAY = dt.datetime(2026, 12, 8, 10, 0)  # a Tuesday
EVENING = dt.datetime(2026, 12, 8, 20, 0)
INSTALL = ["workgraph", "agents", "models", "install", "bespoke-minicheck"]


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    home = tmp_path / "home"
    home.mkdir()
    p = HubPaths(home=home)
    hours.save(p, hours.Hours(start="09:00", end="17:30"))
    wfh.save(p, wfh.Wfh().mark(WFH_DAY.date(), True), today=WFH_DAY.date())
    return p


@pytest.mark.parametrize(
    "argv",
    [
        ["ls", "-la"],
        ["workgraph", "agents", "approve"],
        ["workgraph", "agents", "lessons", "promote", "x"],
        ["workgraph", "agents", "pending", "apply", "client-hooks"],
        ["workgraph", "agents", "secret", "set", "k"],
        ["workgraph", "agents", "todo", "done", "abc"],
        ["workgraph", "agents", "study", "site", "signin", "--open", "3"],
        ["workgraph", "agents", "study", "site", "signin", "--setup"],
        ["workgraph", "agents", "office", "run"],
        ["/tmp/x/workgraph", "agents", "models", "install", "m"],
        ["workgraph", "--home", "/x", "agents", "approve"],
        ["workgraph", "agents", "--x", "approve"],
        ["workgraph", "agents", "study", "generate", "--setup"],
    ],
)
def test_human_only_and_non_workgraph_commands_are_refused(argv: list[str]) -> None:
    assert oq.refused(argv)


def test_parse_refuses_shell_operators() -> None:
    assert oq.parse("workgraph agents study generate --force # rebuild") == [
        "workgraph",
        "agents",
        "study",
        "generate",
        "--force",
    ]
    for bad in ("workgraph a && rm -rf x", "workgraph a | sh", "workgraph $(x)"):
        with pytest.raises(ValueError):
            oq.parse(bad)


def test_queue_waits_through_wfh_and_evening_then_runs_once(paths: HubPaths) -> None:
    item = oq.add(paths, INSTALL, "refused on a WFH day", now=WFH_DAY)
    assert oq.add(paths, INSTALL, now=WFH_DAY)["id"] == item["id"]  # once
    ran: list[list[str]] = []

    def runner(argv: list[str], timeout: int) -> tuple[int, str]:
        ran.append(argv)
        return 0, "installed"

    assert oq.run_due(paths, WFH_DAY, runner)["closed"]  # a WFH day
    assert oq.run_due(paths, EVENING, runner)["closed"].startswith(
        "outside model hours"
    )
    assert ran == []
    got = oq.run_due(paths, OFFICE_DAY, runner)
    assert got == {
        "ran": [{"id": item["id"], "exit": 0, "status": "done"}],
        "closed": "",
    }
    assert ran == [INSTALL]
    assert oq.run_due(paths, OFFICE_DAY, runner)["ran"] == []  # done: not again
    stored = oq.items(paths, all_=True)[0]
    assert stored["output"] == "installed" and stored["tries"] == 1
    assert oct(oq.queue_path(paths).stat().st_mode)[-3:] == "600"


def test_a_failing_command_is_tried_max_tries_times(paths: HubPaths) -> None:
    oq.add(paths, INSTALL, now=WFH_DAY)
    rows: list[dict[str, object]] = []
    for n in range(1, oq.MAX_TRIES + 2):
        oq.run_due(paths, OFFICE_DAY, lambda a, t: (1, "boom"))
        rows = oq.items(paths, all_=True)
        assert rows[0]["tries"] == min(n, oq.MAX_TRIES)
    assert rows[0]["status"] == "failed" and rows[0]["exit"] == 1


def test_todos_refused_only_for_the_day_are_queued_and_stay_open(
    paths: HubPaths,
) -> None:
    todo.add_item(
        paths,
        title="Install the grounding checker on an office day",
        command="workgraph agents models install bespoke-minicheck",
        why="Model installs are refused on a work-from-home day",
    )
    todo.add_item(
        paths,
        title="Approve MCP servers",
        command="workgraph agents approve",
        why="refused on a WFH day",  # still human-only
    )
    todo.add_item(
        paths,
        title="Sign in",
        command="workgraph agents study site signin --open 10",
        why="needs your Google account",
    )
    got = oq.from_todos(paths, WFH_DAY)
    assert [g["argv"] for g in got] == [INSTALL]
    assert got[0]["todo"]
    assert len(todo.list_items(paths)) == 3  # only the developer closes todos


def test_ensure_job_adds_a_model_hours_job_once(paths: HubPaths) -> None:
    assert oq.ensure_job(paths) is True
    assert oq.ensure_job(paths) is False
    job = load_jobs(paths)[oq.JOB]
    assert job.models and job.steps[0].argv == ["workgraph", "agents", "office", "run"]


def _cli(p: HubPaths, *argv: str) -> int:
    from workgraph.__main__ import build_parser
    from workgraph.agents.cli import cmd_agents

    args = build_parser().parse_args(["agents", "--home", str(p.home), *argv])
    return cmd_agents(args)


def test_cli_add_list_and_refuse(
    paths: HubPaths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # inside the model hours `office run` runs the queue: never a real
    # `models install` (it exited 1 at 09:05 on 2026-12-11, failing the suite)
    real_run_due = oq.run_due
    monkeypatch.setattr(
        oq, "run_due", lambda p, **k: real_run_due(p, runner=lambda a, t: (0, ""), **k)
    )
    assert _cli(paths, "office", "add", "--why", "w", "--", *INSTALL) == 0
    out = capsys.readouterr().out
    assert "queued" in out and f"scheduled job {oq.JOB} added" in out
    assert _cli(paths, "office", "list", "--json") == 0
    assert json.loads(capsys.readouterr().out)[0]["argv"] == INSTALL
    assert _cli(paths, "office", "add", "--", "workgraph", "agents", "approve") == 2
    assert _cli(paths, "office", "run") == 0  # closed now or ran: never raises


# --------------------------------------------------- scheduler on a WFH day
def test_model_jobs_do_not_start_on_a_wfh_day(paths: HubPaths) -> None:
    assert not sched_runner._models_open(paths, WFH_DAY)
    assert sched_runner._models_open(paths, OFFICE_DAY)
    assert not sched_runner._models_open(paths, EVENING)


REBUILD = ["workgraph", "agents", "study", "rebuild"]


def test_queue_stops_itself_inside_the_job_time_limit(paths: HubPaths) -> None:
    oq.add(paths, INSTALL, now=WFH_DAY)
    oq.add(paths, REBUILD, now=WFH_DAY)
    t = [0.0]
    limits: list[int] = []

    def runner(argv: list[str], timeout: int) -> tuple[int, str]:
        limits.append(timeout)
        t[0] += oq.QUEUE_BUDGET - 15 * 60  # the install hangs most of the budget
        return 1, "pulling 66%"

    oq.run_due(paths, OFFICE_DAY, runner, clock=lambda: t[0])
    # one command only: with 15 min left the next one gets a 15 min limit...
    assert limits == [oq.RUN_TIMEOUT, 15 * 60]
    assert oq.QUEUE_BUDGET < oq.STEP_TIMEOUT  # never stopped by the scheduler
    ticks = iter([0.0, oq.QUEUE_BUDGET - 5 * 60])  # start, then 5 min left
    limits.clear()
    oq.run_due(paths, OFFICE_DAY, runner, clock=lambda: next(ticks))
    assert limits == []  # ...and none starts with under MIN_START left


def test_queue_stops_when_the_model_hours_close_mid_run(paths: HubPaths) -> None:
    oq.add(paths, INSTALL, now=WFH_DAY)
    oq.add(paths, REBUILD, now=WFH_DAY)
    times = iter([dt.datetime(2026, 12, 8, 17, 10), dt.datetime(2026, 12, 8, 17, 10)])
    ran: list[list[str]] = []

    def runner(argv: list[str], timeout: int) -> tuple[int, str]:
        ran.append(argv)
        return 0, ""

    def now_fn() -> dt.datetime:
        return next(times, dt.datetime(2026, 12, 8, 17, 35))

    oq.run_due(paths, None, runner, now_fn=now_fn)
    assert ran == [INSTALL]  # the rebuild is not started after 17:30
    assert oq.items(paths)[0]["argv"] == REBUILD
    assert oq.items(paths)[0]["tries"] == 0  # no try used


def test_an_install_waiting_for_the_network_holds_nothing_back(
    paths: HubPaths,
) -> None:
    oq.add(paths, INSTALL, now=WFH_DAY)
    oq.add(paths, REBUILD, now=WFH_DAY)
    ran: list[list[str]] = []

    def runner(argv: list[str], timeout: int) -> tuple[int, str]:
        ran.append(argv)
        return (
            (oq.RETRY_LATER, "install waits for a working network")
            if argv == INSTALL
            else (0, "")
        )

    oq.run_due(paths, OFFICE_DAY, runner)
    assert ran == [INSTALL, REBUILD]  # the rebuild still runs
    left = oq.items(paths)
    assert [i["argv"] for i in left] == [INSTALL] and left[0]["tries"] == 0


def test_first_puts_a_command_before_everything_else(paths: HubPaths) -> None:
    oq.add(paths, REBUILD, now=WFH_DAY)
    oq.add(paths, INSTALL, now=WFH_DAY)
    assert [i["argv"] for i in oq.items(paths)] == [REBUILD, INSTALL]
    item = oq.add(paths, INSTALL, now=WFH_DAY, first=True)  # a queued copy moves
    assert [i["argv"] for i in oq.items(paths)] == [INSTALL, REBUILD]
    assert item["tries"] == 0
    ran: list[list[str]] = []
    oq.run_due(paths, OFFICE_DAY, lambda a, t: ran.append(a) or (0, ""))  # type: ignore[func-returns-value]
    assert ran == [INSTALL, REBUILD]


def test_a_self_timed_rebuild_gets_the_whole_budget_and_a_stop_time(
    paths: HubPaths,
) -> None:
    oq.add(paths, INSTALL, now=WFH_DAY)
    oq.add(paths, REBUILD, now=WFH_DAY)
    limits: list[int] = []

    def runner(argv: list[str], timeout: int) -> tuple[int, str]:
        limits.append(timeout)
        return 0, ""

    oq.run_due(paths, OFFICE_DAY, runner, clock=lambda: 0.0)
    assert limits == [oq.RUN_TIMEOUT, oq.QUEUE_BUDGET]
    rc, out = oq._run(["/bin/sh", "-c", f"echo ${oq.STOP_AT_ENV}"], 60)
    import time as _t

    assert rc == 0 and abs(float(out) - (_t.time() + 60)) < 5


def test_closes_at_is_the_end_of_todays_hours() -> None:
    h = hours.Hours(start="09:00", end="17:30")
    assert h.closes_at(OFFICE_DAY) == dt.datetime(2026, 12, 8, 17, 30)
    assert h.closes_at(EVENING) is None


# ---- the queue gives way to another job's fixed time -------------------------------
def _study_job(p: HubPaths, at: list[str], once: bool = False) -> None:
    from workgraph.agents.schedule.model import Job, Step, save_jobs

    jobs = load_jobs(p)
    jobs["study"] = Job(
        name="study",
        steps=[Step(["workgraph", "agents", "study", "tick"], 2700)],
        at=at,
        once_per_day_after_success=once,
    )
    save_jobs(p, jobs)


def test_a_rebuild_stops_before_the_next_daily_slot(paths: HubPaths) -> None:
    """Real log 2026-12-10: office-queue ran `study rebuild` 12:25-15:06 and
    the study tick due at 09:00 (and 13:00) started only at 15:06. A rebuild
    started at 12:25 now must stop by 13:00, and nothing starts at 12:55."""
    _study_job(paths, ["09:00", "11:00", "13:00", "15:00"])
    oq.add(paths, REBUILD, now=WFH_DAY)
    limits: list[int] = []
    logs: list[str] = []

    def runner(argv: list[str], timeout: int) -> tuple[int, str]:
        limits.append(timeout)
        return oq.RETRY_LATER, "no time for one more day"

    oq.run_due(paths, dt.datetime(2026, 12, 10, 12, 25), runner)
    assert limits == [35 * 60]  # up to 13:00, not the 3 h 50 min budget
    limits.clear()
    oq.run_due(paths, dt.datetime(2026, 12, 10, 12, 55), runner, log=logs.append)
    assert limits == [] and logs == [
        "office queue stops: study 13:00 is due; the queue goes on after it"
    ]


def test_a_command_that_cannot_pause_keeps_its_limit(paths: HubPaths) -> None:
    _study_job(paths, ["11:00"])
    oq.add(paths, ["workgraph", "agents", "study", "notes", "index"], now=WFH_DAY)
    limits: list[int] = []

    def runner(argv: list[str], timeout: int) -> tuple[int, str]:
        limits.append(timeout)
        return 0, ""

    oq.run_due(paths, dt.datetime(2026, 12, 8, 10, 0), runner)
    assert limits == [oq.RUN_TIMEOUT]  # killing it at 11:00 would lose its work


def test_no_slot_means_the_old_budget(paths: HubPaths) -> None:
    oq.add(paths, REBUILD, now=WFH_DAY)
    limits: list[int] = []
    oq.run_due(
        paths, OFFICE_DAY, lambda a, t: limits.append(t) or (0, ""), clock=lambda: 0.0
    )
    assert limits == [oq.QUEUE_BUDGET]


def test_next_slot_skips_a_once_a_day_job_done_today(paths: HubPaths) -> None:
    from workgraph.agents.schedule.model import load_state, save_state

    _study_job(paths, ["11:30"], once=True)
    now = dt.datetime(2026, 12, 10, 10, 0)
    assert oq.next_slot(paths, now) == (90 * 60, "study 11:30")
    state = load_state(paths)
    state["jobs"]["study"] = {"last_success": "2026-12-10T09:05:00"}
    save_state(paths, state)
    assert oq.next_slot(paths, now) is None


def test_an_eval_run_stops_before_the_next_daily_slot(paths: HubPaths) -> None:
    """Real queue 2026-12-13: `study eval run` (275 calls left) came first, with
    a plain 2 h limit; started at 09:31 it would have held the 10:00 and 11:00
    jobs back. It plans its own time now, like a rebuild."""
    _study_job(paths, ["09:00", "11:00"])
    oq.add(paths, ["workgraph", "agents", "study", "eval", "run"], now=WFH_DAY)
    limits: list[int] = []

    def runner(argv: list[str], timeout: int) -> tuple[int, str]:
        limits.append(timeout)
        return oq.RETRY_LATER, "measurements left"

    oq.run_due(paths, dt.datetime(2026, 12, 14, 9, 31), runner)
    assert limits == [89 * 60]  # up to 11:00, not RUN_TIMEOUT (2 h)
    (item,) = oq.items(paths)
    assert item["status"] == "pending" and item.get("tries", 0) == 0


def test_an_overdue_job_not_started_holds_the_queue_for_a_while(
    paths: HubPaths,
) -> None:
    """Real log 2026-12-14: career-leads (11:30) was held back by the network
    after a wake; at 11:58 the queue saw no slot ahead and ran 57 min."""
    from workgraph.agents.schedule.model import load_state, save_state

    _study_job(paths, ["11:30"], once=True)
    day = dt.datetime(2026, 12, 14)
    assert oq.next_slot(paths, day.replace(hour=11, minute=58)) == (
        0.0,
        "study 11:30",
    )
    # 30 min after its time it no longer holds the queue (no VPN all day)
    assert oq.next_slot(paths, day.replace(hour=12, minute=1)) is None
    # once it has started for that time, only later times count, as before
    state = load_state(paths)
    state["jobs"]["study"] = {"last_start": "2026-12-14T11:31:00"}
    save_state(paths, state)
    assert oq.next_slot(paths, day.replace(hour=11, minute=58)) is None
