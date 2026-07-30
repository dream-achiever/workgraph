# SPDX-License-Identifier: Apache-2.0
"""Tests for DiscoveryService reconcile and FS signals."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from helpers_discovery import make_git_repo
from workgraph.config import DiscoveryConfig
from workgraph.db import Database, JobStatus, JobStore, Migrator
from workgraph.discovery import (
    EVENT_REPO_DISCOVERED,
    EVENT_REPO_GIT_CHANGED,
    EVENT_REPO_MISSING,
    ManualGitStateWatch,
    RepoStore,
    build_discovery_service,
)
from workgraph.events import EventBus
from workgraph.platform import Clock
from workgraph.scheduler import RepoWorkScheduler, Scheduler


class FakeClock(Clock):
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._now.timestamp()

    def advance(self, delta: timedelta) -> None:
        self._now = self._now + delta


def test_reconcile_discovers_and_signals(tmp_path: Path) -> None:
    root = tmp_path / "src"
    repo = make_git_repo(root / "app")

    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repos = RepoStore(db)
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe("*", lambda e: seen.append(e.type))
    watch = ManualGitStateWatch()
    work = RepoWorkScheduler(
        jobs=jobs,
        repos=repos,
        clock=clock,
        debounce=timedelta(seconds=1),
    )
    svc = build_discovery_service(
        config=DiscoveryConfig(roots=(root,), debounce_ms=1000, rescan_seconds=30),
        repos=repos,
        work=work,
        bus=bus,
        clock=clock,
        watch=watch,
        interval_scheduler=Scheduler(clock=clock),
    )
    svc.start()
    assert EVENT_REPO_DISCOVERED in seen
    assert len(repos.list_repos()) == 1
    repo_id = repos.list_repos()[0].id

    # Discovery enqueues an initial sync; clear it so FS-gating assertions are clean.
    from workgraph.discovery.models import coalesce_key_for

    jobs.cancel_pending(coalesce_key_for(repo_id))
    assert jobs.list_jobs(status=JobStatus.PENDING) == []

    watch.emit(repo_id, "objects/xx")  # ignored
    watch.emit(repo_id, "index")  # observe-only — must not enqueue
    assert jobs.list_jobs(status=JobStatus.PENDING) == []
    watch.emit(repo_id, "HEAD")
    assert EVENT_REPO_GIT_CHANGED in seen
    assert len(jobs.list_jobs(status=JobStatus.PENDING)) == 1

    shutil.rmtree(repo.path)
    svc.reconcile()
    assert EVENT_REPO_MISSING in seen
    assert repos.list_repos()[0].status.value == "missing"
    svc.stop()
    db.close()


def test_reconcile_isolates_failing_publish_and_signal_on_discover(
    tmp_path: Path,
) -> None:
    root = tmp_path / "src"
    make_git_repo(root / "app")

    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repos = RepoStore(db)
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    bus = EventBus()

    def _raise(_event: object) -> None:
        raise RuntimeError("boom")

    bus.subscribe(EVENT_REPO_DISCOVERED, _raise)
    watch = ManualGitStateWatch()
    work = RepoWorkScheduler(
        jobs=jobs,
        repos=repos,
        clock=clock,
        debounce=timedelta(seconds=1),
    )
    svc = build_discovery_service(
        config=DiscoveryConfig(roots=(root,), debounce_ms=1000, rescan_seconds=30),
        repos=repos,
        work=work,
        bus=bus,
        clock=clock,
        watch=watch,
    )

    active_ids = svc.reconcile()  # must not raise despite the failing subscriber

    assert len(repos.list_repos()) == 1
    repo_id = repos.list_repos()[0].id
    assert active_ids == [repo_id]
    # work.signal still ran despite the publish above it having failed first.
    assert len(jobs.list_jobs(status=JobStatus.PENDING)) == 1
    db.close()


def test_reconcile_isolates_failing_publish_on_missing(tmp_path: Path) -> None:
    root = tmp_path / "src"
    repo = make_git_repo(root / "app")

    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repos = RepoStore(db)
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    bus = EventBus()
    watch = ManualGitStateWatch()
    work = RepoWorkScheduler(
        jobs=jobs,
        repos=repos,
        clock=clock,
        debounce=timedelta(seconds=1),
    )
    svc = build_discovery_service(
        config=DiscoveryConfig(roots=(root,), debounce_ms=1000, rescan_seconds=30),
        repos=repos,
        work=work,
        bus=bus,
        clock=clock,
        watch=watch,
    )
    svc.reconcile()

    def _raise(_event: object) -> None:
        raise RuntimeError("boom")

    bus.subscribe(EVENT_REPO_MISSING, _raise)
    shutil.rmtree(repo.path)

    svc.reconcile()  # must not raise despite the failing subscriber

    assert repos.list_repos()[0].status.value == "missing"
    db.close()


def test_poll_rescan(tmp_path: Path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    repos = RepoStore(db)
    work = RepoWorkScheduler(
        jobs=JobStore(db),
        repos=repos,
        clock=clock,
        debounce=timedelta(0),
    )
    sched = Scheduler(clock=clock)
    svc = build_discovery_service(
        config=DiscoveryConfig(roots=(root,), rescan_seconds=10),
        repos=repos,
        work=work,
        clock=clock,
        watch=ManualGitStateWatch(),
        interval_scheduler=sched,
    )
    svc.start()
    make_git_repo(root / "late")
    clock.advance(timedelta(seconds=10))
    fired = svc.poll(clock.now())
    assert "discovery.rescan" in fired
    assert len(repos.list_repos()) == 1
    svc.stop()
    db.close()
