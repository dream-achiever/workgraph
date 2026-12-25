# SPDX-License-Identifier: Apache-2.0
"""``schedule run`` while another job holds the machine lock: it names that
job and can ``--wait``; ``<feature> schedule add`` means ``install``."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
from collections.abc import Generator
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import cli as scli
from workgraph.agents.schedule import runner
from workgraph.agents.schedule.action import add_action_argument, schedule_action
from workgraph.agents.schedule.holder import holder_file
from workgraph.agents.schedule.model import Job, Step, save_jobs
from workgraph.state import write_json_atomic


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    scli.add_schedule_parser(parser.add_subparsers(dest="command"))
    return scli.cmd_schedule(parser.parse_args(["schedule", *argv]), paths)


def _fake_run(monkeypatch: pytest.MonkeyPatch, seen: list[str]) -> None:
    def run_job(p: HubPaths, job: Job, *, force: bool, reason: str) -> runner.RunReport:
        seen.append(runner.lock_holder(p))
        return runner.RunReport(job.name, "ok", "t")

    monkeypatch.setattr(runner, "run_job", run_job)


def test_busy_run_names_the_running_job(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    save_jobs(paths, {"j": Job("j", [Step(["true"])])})
    with runner.machine_lock(paths) as got:
        assert got
        runner.note_holder(paths, "job study-site-index")
        assert _cli(paths, "run", "j") == 75
    out = capsys.readouterr().out
    assert "another job is running: job study-site-index (pid " in out
    assert "schedule run j --wait" in out


def test_holder_of_an_ended_process_is_not_named(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    save_jobs(paths, {"j": Job("j", [Step(["true"])])})
    gone = {"pid": 2**22 + 12345, "what": "job old", "since": "x"}
    holder_file(paths).parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(holder_file(paths), gone)
    assert runner.lock_holder(paths) == ""
    with runner.machine_lock(paths):
        assert _cli(paths, "run", "j") == 75
    assert "running: a dispatcher tick;" in capsys.readouterr().out


def test_wait_blocks_then_runs(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_jobs(paths, {"j": Job("j", [Step(["true"])])})
    seen: list[str] = []
    _fake_run(monkeypatch, seen)
    waits: list[bool] = []

    @contextlib.contextmanager
    def lock(p: HubPaths, *, wait: bool = False) -> Generator[bool]:
        waits.append(wait)
        yield wait  # busy until the caller waits

    monkeypatch.setattr(runner, "machine_lock", lock)
    assert _cli(paths, "run", "j", "--wait") == 0
    assert waits == [False, True]
    assert "waiting for a dispatcher tick to end" in capsys.readouterr().err
    assert seen and seen[0].startswith("job j (schedule run) (pid ")


def test_free_lock_runs_at_once_and_notes_the_job(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_jobs(paths, {"j": Job("j", [Step(["true"])])})
    seen: list[str] = []
    _fake_run(monkeypatch, seen)
    assert _cli(paths, "run", "j") == 0
    assert seen[0].startswith("job j (schedule run)")


def test_dispatch_notes_each_job_it_runs(paths: HubPaths) -> None:
    seen: list[str] = []

    def step(argv: list[str], timeout: int, log: Path) -> runner.StepResult:
        seen.append(runner.lock_holder(paths))
        return runner.StepResult(argv, 0, 0.1, "")

    env = runner.Env(now=lambda: dt.datetime(2026, 11, 17, 9, 5), step=step)
    save_jobs(paths, {"a": Job("a", [Step(["x"])], every_minutes=5)})
    assert [r["job"] for r in runner.dispatch(paths, env=env)["runs"]] == ["a"]
    assert seen and seen[0].startswith("job a (pid ")


@pytest.mark.parametrize(
    ("word", "action"),
    [("add", "install"), ("install", "install"), ("uninstall", "remove")],
)
def test_schedule_action_aliases(word: str, action: str) -> None:
    parser = argparse.ArgumentParser()
    add_action_argument(parser)
    assert parser.parse_args([word]).action == action
    assert schedule_action(word) == action


def test_unknown_action_still_refused() -> None:
    parser = argparse.ArgumentParser()
    add_action_argument(parser)
    with pytest.raises(SystemExit):
        parser.parse_args(["bogus"])


def test_evolve_schedule_add_parses() -> None:
    from workgraph.agents.evolve.cli import add_evolve_parser

    parser = argparse.ArgumentParser()
    add_evolve_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["evolve", "schedule", "add"])
    assert args.action == "install"
