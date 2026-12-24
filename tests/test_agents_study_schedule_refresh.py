# SPDX-License-Identifier: Apache-2.0
"""Installed study jobs follow the installed version (``agents sync`` step)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from workgraph.agents import HubPaths
from workgraph.agents.schedule.model import load_jobs, save_jobs
from workgraph.agents.study import schedule_refresh as sr
from workgraph.agents.study import siteindex_run


def _hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    return paths


def _install_with_old_sites_limit(paths: HubPaths, enabled: bool = True) -> None:
    jobs = sr.wanted(paths)
    keep = {n: j for n, j in jobs.items() if n != "study-talks"}
    old = keep[siteindex_run.JOB]
    old.steps[0].timeout_s = 720  # what 2026-12-14 still had stored
    old.enabled = enabled
    save_jobs(paths, keep)


def test_changed_job_is_rewritten_and_switch_kept(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    _install_with_old_sites_limit(paths, enabled=False)
    assert sr.refresh(paths) == [siteindex_run.JOB]
    job = load_jobs(paths)[siteindex_run.JOB]
    assert job.steps[0].timeout_s == siteindex_run.schedule_job().steps[0].timeout_s
    assert job.enabled is False  # the developer turned it off: stays off
    assert sr.refresh(paths) == []  # idempotent: nothing to do the second time


def test_missing_jobs_are_never_added(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    _install_with_old_sites_limit(paths)
    sr.refresh(paths)
    assert "study-talks" not in load_jobs(paths)


def test_nothing_happens_when_study_is_not_installed(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    job = siteindex_run.schedule_job()
    job.steps[0].timeout_s = 720
    save_jobs(paths, {job.name: job})
    assert sr.refresh(paths) == []
    assert load_jobs(paths)[job.name].steps[0].timeout_s == 720


def test_dry_run_reports_and_writes_nothing(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    _install_with_old_sites_limit(paths)
    assert sr.refresh(paths, dry_run=True) == [siteindex_run.JOB]
    assert load_jobs(paths)[siteindex_run.JOB].steps[0].timeout_s == 720


def test_sync_step_logs_and_never_raises(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    _install_with_old_sites_limit(paths)
    lines: list[str] = []
    ctx = SimpleNamespace(
        paths=paths, dry_run=False, log=lines.append, warn=lines.append
    )
    sr.sync_jobs(ctx)
    assert lines == [f"study jobs refreshed from this version: {siteindex_run.JOB}"]
    (paths.agents_dir / "schedule.json").write_text("{not json")
    lines.clear()
    sr.sync_jobs(ctx)  # a broken file: set aside and reported (ADR-0102), no crash
    assert lines == []
    assert not (paths.agents_dir / "schedule.json").exists()
    [kept] = paths.agents_dir.glob("schedule.json.corrupt-*")
    assert kept.read_text() == "{not json"
