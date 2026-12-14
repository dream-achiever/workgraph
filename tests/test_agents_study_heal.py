# SPDX-License-Identifier: Apache-2.0
"""The daily study run repairs itself: runtime start, stuck writer, lean
pack, another concept, one message a day. No models, no network."""

from __future__ import annotations

import datetime as dt
import os
import signal
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import heal, runner
from workgraph.agents.study.config import StudyConfig, study_dir

DAY = dt.date(2026, 11, 24)
NOW = dt.datetime(2026, 11, 24, 9, 0)


def _p(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path)


def test_failures_go_retry_then_lean_then_restart_never_skip(tmp_path: Path) -> None:
    paths, logs = _p(tmp_path), []
    assert heal.failed(paths, DAY, "Raft", "boom", logs.append) == "retry"
    assert heal.failed(paths, DAY, "Raft", "boom", logs.append) == "lean"
    assert heal.plan(paths, DAY).lean
    assert heal.failed(paths, DAY, "Raft", "boom", logs.append) == "restart-concept"
    assert heal.plan(paths, DAY).restart == {"raft"}
    assert heal.take_restart(paths, DAY) == {"raft"}
    assert heal.take_restart(paths, DAY) == set()  # once, then plain retries
    assert heal.failed(paths, DAY, "Raft", "boom", logs.append) == "retry"
    assert heal.plan(paths, DAY).restart == set()
    kinds = [r["kind"] for r in heal.journal(paths)]
    assert kinds == ["lean", "restart-concept"]
    assert all(line.startswith("self-repair:") for line in logs)
    # a new study day starts clean
    assert heal.plan(paths, DAY + dt.timedelta(days=1)) == heal.Plan()


def test_lean_plan_shrinks_the_pack_only_when_needed() -> None:
    cfg = StudyConfig()
    assert heal.Plan().apply(cfg) is cfg
    lean = heal.Plan(lean=True).apply(cfg)
    assert lean.questions == min(cfg.questions, heal.LEAN_QUESTIONS)
    assert lean.primer is False and lean.revise_rounds <= 1
    assert cfg.primer == StudyConfig().primer  # the config itself is untouched


def test_runtime_errors_are_retried_sooner(tmp_path: Path) -> None:
    paths = _p(tmp_path)
    assert heal.retry_after(paths, DAY) == heal.DEFAULT_RETRY
    err = '/api/chat: HTTP 500 {"error":"timed out waiting for llama-server to start"}'
    heal.failed(paths, DAY, "", err, lambda m: None)
    assert heal.retry_after(paths, DAY) == heal.RUNTIME_RETRY
    state = {"last_error_at": (NOW - dt.timedelta(minutes=6)).isoformat()}
    cfg = StudyConfig()
    assert runner.may_generate(cfg, NOW, state, heal.RUNTIME_RETRY) == (
        runner.may_generate(cfg, NOW, {})
    )
    assert not runner.may_generate(cfg, NOW, state, heal.DEFAULT_RETRY)
    assert runner.may_generate(cfg, NOW, {"last_error_at": "garbage"}) == (
        runner.may_generate(cfg, NOW, {})
    )


def test_success_resets_the_counters(tmp_path: Path) -> None:
    paths = _p(tmp_path)
    heal.failed(paths, DAY, "X", "boom", lambda m: None)
    heal.failed(paths, DAY, "X", "boom", lambda m: None)
    heal.succeeded(paths)
    assert not heal.plan(paths, DAY).lean


def test_runtime_down_is_started_before_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(heal, "WAIT_TRIES", 6)  # conftest sets 0
    paths, calls, ups = _p(tmp_path), [], iter([False, False, True])
    ok = heal.before_write(
        paths, NOW, lambda m: None, up=lambda p: next(ups),
        start=lambda p, e: (calls.append(e), (True, "repair start-ollama: exit 0"))[1],
        wait=lambda s: None,
    )  # fmt: skip
    assert ok and len(calls) == 1
    assert heal.journal(paths)[-1]["kind"] == "start-runtime"
    still_down = heal.before_write(
        paths, NOW, lambda m: None, up=lambda p: False,
        start=lambda p, e: (False, "repair start-ollama: exit 1"), wait=lambda s: None,
    )  # fmt: skip
    assert not still_down
    assert heal.before_write(paths, NOW, up=lambda p: True, start=None)  # type: ignore[arg-type]


def _lock(paths: HubPaths, pid: int) -> Path:
    d = study_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    (d / ".generate.lock").write_text(f"{pid}\n", encoding="utf-8")
    log = d / "logs" / "generate.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("x", encoding="utf-8")
    (log.parent / "writer.pid").write_text(f"{pid}\n", encoding="utf-8")
    return log


def test_a_silent_writer_is_stopped_a_busy_one_is_not(tmp_path: Path) -> None:
    paths, killed = _p(tmp_path), []
    log = _lock(paths, 4242)
    mtime = log.stat().st_mtime
    now = dt.datetime.fromtimestamp(mtime)

    def kill(pid: int, sig: int) -> None:
        killed.append((pid, sig))

    assert not heal.stuck(paths, now + dt.timedelta(minutes=10), True, log, kill)
    assert not heal.stuck(paths, now + dt.timedelta(hours=2), False, log, kill)
    assert heal.stuck(
        paths, now + dt.timedelta(minutes=41), True, log, kill, sleep=lambda s: None
    )
    # its stack goes to the log first, then it is stopped
    assert killed == [(4242, signal.SIGUSR1), (4242, signal.SIGTERM)]
    assert heal.journal(paths)[-1]["kind"] == "stuck-writer"
    log = _lock(paths, 4242)
    (log.parent / "writer.pid").write_text("999\n", encoding="utf-8")
    later = dt.datetime.fromtimestamp(log.stat().st_mtime) + dt.timedelta(hours=2)
    assert not heal.stuck(paths, later, True, log, kill)  # a manual run: left alone
    assert len(killed) == 2
    _lock(paths, os.getpid())  # never itself
    assert not heal.stuck(paths, now + dt.timedelta(hours=2), True, log, kill)


def test_one_message_a_day_only_after_repairs_ran_out(tmp_path: Path) -> None:
    paths, posts = _p(tmp_path), []

    def post(title: str, body: str) -> None:
        posts.append((title, body))

    heal.failed(paths, DAY, "X", "HTTP 401 unauthorized", lambda m: None)
    assert not heal.needs_you(paths, DAY, "HTTP 401 unauthorized", post)
    for _ in range(2):
        heal.failed(paths, DAY, "X", "HTTP 401 unauthorized", lambda m: None)
    assert heal.needs_you(paths, DAY, "HTTP 401 unauthorized", post)
    assert not heal.needs_you(paths, DAY, "HTTP 401 unauthorized", post)
    assert len(posts) == 1 and "Sign in again" in posts[0][1]


def test_broken_heal_file_starts_clean(tmp_path: Path) -> None:
    paths = _p(tmp_path)
    study_dir(paths).mkdir(parents=True)
    (study_dir(paths) / "heal.json").write_text("{nope", encoding="utf-8")
    (study_dir(paths) / "heal.jsonl").write_text("nope\n[1]\n", encoding="utf-8")
    assert heal.plan(paths, DAY) == heal.Plan()
    assert heal.journal(paths) == []
    assert heal.failed(paths, DAY, "X", "boom", lambda m: None) == "retry"


def test_background_start_records_its_writer_pid(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from workgraph.agents.study import background

    paths = _p(tmp_path)
    started = background.start(paths, popen=lambda *a, **k: SimpleNamespace(pid=31337))
    assert background.pid_file(paths).read_text().strip() == "31337"
    assert heal._started_pid(started.log) == 31337


# ---------------------------------------------------------------- watchdog
def _job() -> object:
    from workgraph.agents.study import cli

    return cli.study_job()


def _sched_state(paths: HubPaths, last: dt.datetime | None) -> None:
    from workgraph.agents.schedule.model import load_state, state_file

    data = load_state(paths)
    data["jobs"]["study"] = {"last_start": last.isoformat()} if last else {}
    state_file(paths).parent.mkdir(parents=True, exist_ok=True)
    state_file(paths).write_text(__import__("json").dumps(data), encoding="utf-8")


def test_watchdog_puts_back_a_missing_or_disabled_job_and_runs_the_tick(
    tmp_path: Path,
) -> None:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    paths, ticks = _p(tmp_path), []
    cfg = StudyConfig()
    now = next(
        dt.datetime(2026, 11, 24, h, 0) for h in range(24)
        if not cfg.in_quiet(dt.datetime(2026, 11, 24, h, 0))
    )  # fmt: skip
    assert heal.watchdog(paths, now, cfg, _job, lambda: pytest.fail("ran")) == ""
    from workgraph.agents.study import cli

    save_jobs(paths, {"study-lock": cli.lock_job()})  # scheduling is set up
    msg = heal.watchdog(paths, now, cfg, _job, lambda: ticks.append(1), lambda m: None)
    assert "missing from the schedule" in msg and ticks == [1]
    jobs = load_jobs(paths)
    assert jobs["study"].enabled
    jobs["study"].enabled = False
    save_jobs(paths, jobs)
    msg = heal.watchdog(paths, now, cfg, _job, lambda: ticks.append(1), lambda m: None)
    assert "disabled" in msg and load_jobs(paths)["study"].enabled
    # ran recently: nothing to do
    _sched_state(paths, now - dt.timedelta(minutes=10))
    assert heal.watchdog(paths, now, cfg, _job, lambda: ticks.append(1)) == ""
    # silent for 31 minutes: the lock job runs the tick
    _sched_state(paths, now - dt.timedelta(minutes=31))
    msg = heal.watchdog(paths, now, cfg, _job, lambda: ticks.append(1), lambda m: None)
    assert "has not started since" in msg and len(ticks) == 3


def test_watchdog_respects_remove_pause_and_quiet(tmp_path: Path) -> None:
    paths = _p(tmp_path)
    cfg = StudyConfig()
    now = next(
        dt.datetime(2026, 11, 24, h, 0) for h in range(24)
        if not cfg.in_quiet(dt.datetime(2026, 11, 24, h, 0))
    )  # fmt: skip
    for key in ("unscheduled", "paused"):
        state = runner.load_state(paths)
        state.update({"unscheduled": False, "paused": False, key: True})
        runner.save_state(paths, state)
        assert heal.watchdog(paths, now, cfg, _job, lambda: pytest.fail("ran")) == ""
    state = runner.load_state(paths)
    state.update(unscheduled=False, paused=False)
    runner.save_state(paths, state)
    quiet = next(
        dt.datetime(2026, 11, 24, h, 0) for h in range(24)
        if cfg.in_quiet(dt.datetime(2026, 11, 24, h, 0))
    )  # fmt: skip
    assert heal.watchdog(paths, quiet, cfg, _job, lambda: pytest.fail("ran")) == ""
