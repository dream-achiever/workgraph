# SPDX-License-Identifier: Apache-2.0
"""Tests for RepoWorkScheduler debounce and mutual exclusion."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from workgraph.db import Database, JobStatus, JobStore, Migrator
from workgraph.discovery.models import DiscoveredRepo, fingerprint_git_dir
from workgraph.discovery.store import RepoStore
from workgraph.platform import Clock
from workgraph.scheduler import RepoWorkScheduler


class FakeClock(Clock):
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._now.timestamp()

    def advance(self, delta: timedelta) -> None:
        self._now = self._now + delta


def _seed_repo(tmp_path: Path, db: Database) -> tuple[RepoStore, str]:
    git = tmp_path / "r" / ".git"
    git.mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    repos = RepoStore(db)
    discovered = DiscoveredRepo(
        path=(tmp_path / "r").resolve(),
        git_dir=git.resolve(),
        fingerprint=fingerprint_git_dir(git.resolve()),
    )
    repo = repos.upsert_discovered(discovered)
    return repos, repo.id


def test_debounce_cancels_pending(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repos, repo_id = _seed_repo(tmp_path, db)
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    sched = RepoWorkScheduler(
        jobs=jobs,
        repos=repos,
        clock=clock,
        debounce=timedelta(seconds=2),
    )
    first = sched.signal(repo_id, reason="fs:HEAD")
    assert first is not None
    clock.advance(timedelta(seconds=0.5))
    second = sched.signal(repo_id, reason="fs:refs/heads/main")
    assert second is not None
    assert second.id != first.id
    assert jobs.get(first.id).status == JobStatus.CANCELLED
    assert jobs.get(second.id).status == JobStatus.PENDING
    payload = json.loads(second.payload)
    assert payload["reason"] == "fs:refs/heads/main"
    db.close()


def test_signal_unknown_repo(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    sched = RepoWorkScheduler.with_system_clock(
        JobStore(db),
        RepoStore(db),
        debounce_ms=1,
    )
    assert sched.signal("missing", reason="x") is None
    db.close()


def test_on_job_finished_ignores_bad_payload(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repos, _repo_id = _seed_repo(tmp_path, db)
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    sched = RepoWorkScheduler(
        jobs=jobs,
        repos=repos,
        clock=clock,
        debounce=timedelta(0),
    )
    job = jobs.enqueue("repo.sync", payload="not-json", coalesce_key="repo-sync:x")
    sched.on_job_finished(job, True)
    other = jobs.enqueue("other", payload="{}")
    sched.on_job_finished(other, False)
    db.close()


def test_mutual_exclusion_sets_dirty(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repos, repo_id = _seed_repo(tmp_path, db)
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    sched = RepoWorkScheduler(
        jobs=jobs,
        repos=repos,
        clock=clock,
        debounce=timedelta(seconds=0),
    )
    job = sched.signal(repo_id, reason="fs:HEAD")
    assert job is not None
    claimed = jobs.claim_next(now=clock.now().isoformat())
    assert claimed is not None
    assert sched.signal(repo_id, reason="fs:refs/heads/main") is None
    assert repos.get(repo_id).dirty is True
    jobs.mark_succeeded(claimed.id)
    sched.on_job_finished(jobs.get(claimed.id), True)
    assert repos.get(repo_id).dirty is False
    pending = [
        j
        for j in jobs.list_jobs(status=JobStatus.PENDING)
        if j.coalesce_key and j.coalesce_key.startswith("repo-sync:")
    ]
    assert len(pending) == 1
    db.close()
