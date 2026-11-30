# SPDX-License-Identifier: Apache-2.0
"""career presence: the automation repairs itself (job watch) and the
recruiter score trend turns a drop into an idea (ADR-0091)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from test_agents_career_presence import FakeGh, _export, _run
from test_agents_career_presence import _offline_icons as _offline_icons
from test_agents_career_presence import paths as paths
from workgraph.agents.career import cli_presence
from workgraph.agents.career.presence import improve, repair, watch
from workgraph.agents.context import HubPaths
from workgraph.agents.evolve import probes
from workgraph.agents.schedule.model import (
    Step,
    load_jobs,
    load_state,
    save_jobs,
    save_state,
)

NOW = dt.datetime(2026, 12, 10, 9, 0)


def _up(_: HubPaths) -> dict[str, Any]:
    return {"installed": True, "loaded": True}


def _down(_: HubPaths) -> dict[str, Any]:
    return {"installed": False, "loaded": False}


def _check(paths: HubPaths, **kw: Any) -> watch.Watch:
    kw.setdefault("dispatcher", _up)
    return watch.check(paths, cli_presence.presence_job(), NOW, **kw)


def _ran(paths: HubPaths, **job: Any) -> None:
    state = load_state(paths)
    state["jobs"][cli_presence.JOB] = job
    save_state(paths, state)


def test_missing_job_is_installed_again_and_logged(paths: HubPaths) -> None:
    w = _check(paths)
    assert cli_presence.JOB in load_jobs(paths)
    assert w.repairs and "installed it again" in w.repairs[0]
    assert "installed it again" in repair.load(paths)["repairs"][-1]
    assert _check(paths).repairs == []  # healthy now: nothing more to do


def test_job_you_removed_is_never_put_back(paths: HubPaths) -> None:
    assert cli_presence._schedule(paths, "install") == 0
    assert cli_presence._schedule(paths, "remove") == 0
    w = _check(paths)
    assert cli_presence.JOB not in load_jobs(paths)
    assert w.repairs == [] and w.problems == []
    assert cli_presence._schedule(paths, "install") == 0
    jobs = load_jobs(paths)
    del jobs[cli_presence.JOB]
    save_jobs(paths, jobs)
    assert _check(paths).repairs  # installed again: removal was undone by you


def test_outdated_command_is_rewritten_keeping_your_time(paths: HubPaths) -> None:
    job = cli_presence.presence_job()
    job.steps = [Step(["workgraph", "agents", "career", "presence", "sync"], 60)]
    job.at = ["07:15"]
    save_jobs(paths, {job.name: job})
    w = _check(paths)
    got = load_jobs(paths)[job.name]
    assert "old command" in w.repairs[0]
    assert got.steps[0].argv[-1] == "--auto" and got.at == ["07:15"]


def test_turned_off_job_and_stopped_scheduler_are_reported_not_changed(
    paths: HubPaths,
) -> None:
    job = cli_presence.presence_job()
    job.enabled = False
    save_jobs(paths, {job.name: job})
    w = _check(paths, dispatcher=_down)
    assert not load_jobs(paths)[job.name].enabled  # your choice stays
    assert any("turned off" in p for p in w.problems)
    assert any("schedule install" in p for p in w.problems)


def test_failed_and_stale_runs_are_reported(paths: HubPaths) -> None:
    cli_presence._schedule(paths, "install")
    _ran(paths, last_status="failed", last_success="2026-12-01T08:30:00")
    w = _check(paths)
    assert any("failed" in p for p in w.problems)
    assert any("since 2026-12-01 (9 days)" in p for p in w.problems)
    _ran(paths, last_status="ok", last_success="2026-12-10T08:30:00")
    assert _check(paths).problems == []


def test_watch_command_exit_code(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(watch, "_dispatcher", _up)
    assert _run(paths, FakeGh(), presence_command="watch") == 0
    assert "daily job healthy" in capsys.readouterr().out
    monkeypatch.setattr(watch, "_dispatcher", _down)
    assert _run(paths, FakeGh(), presence_command="watch") == 1


def test_daily_run_tells_job_problems_once(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(cli_presence, "_notify", lambda p, c, t: sent.append(t))
    monkeypatch.setattr(watch, "_dispatcher", _down)
    _export(tmp_path / "dl")
    for _ in range(2):
        _run(paths, FakeGh(), auto=True)
    told = [s for s in sent if s.startswith("Profile automation")]
    assert len(told) == 1 and "scheduler" in told[0]


def test_score_drop_names_the_newly_failing_check(paths: HubPaths) -> None:
    assert improve.score_trend(paths, 80, {"bio": ""}, "2026-12-01") == []
    assert improve.score_trend(paths, 85, {}, "2026-12-02") == []
    ideas = improve.score_trend(
        paths, 70, {"bio": "", "license": "add a license"}, "2026-12-03"
    )
    assert ideas == [
        "recruiter score fell 85 -> 70: bio fails now",
        "recruiter score fell 85 -> 70: license fails now; add a license",
    ]
    improve.score_trend(paths, 75, {}, "2026-12-03")  # same day: replaced
    hist = repair.load(paths)["score_history"]
    assert [h["day"] for h in hist] == ["2026-12-01", "2026-12-02", "2026-12-03"]


def test_doctor_shows_score_trend(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(watch, "_dispatcher", _up)
    _export(tmp_path / "dl")
    _run(paths, FakeGh(), presence_command="doctor")
    out = capsys.readouterr().out
    assert "recruiter score: " in out and "daily job healthy" in out


def test_evolve_watches_presence_only_when_set_up(tmp_path: Path) -> None:
    names = [p.name for p in probes.builtin(tmp_path)]
    assert names == ["hub:doctor"]
    (tmp_path / "career").mkdir()
    (tmp_path / "career" / "presence.json").write_text("{}")
    probe = probes.builtin(tmp_path)[-1]
    assert probe.name == "career:presence-watch" and probe.argv[-1] == "watch"
