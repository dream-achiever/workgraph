# SPDX-License-Identifier: Apache-2.0
"""Tests for SQLite database, migrations, and job store."""

from __future__ import annotations

from pathlib import Path

from workgraph.db import Database, JobStatus, JobStore, Migrator, iter_migrations


def test_migrate_and_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    migrator = Migrator(db)
    assert migrator.current_version() == 0
    assert migrator.migrate() >= 5
    assert migrator.migrate() >= 5
    assert next(iter(iter_migrations()))[0] == 1
    db.close()


def test_job_enqueue_claim_succeed(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    job = store.enqueue("sync", payload='{"repo":"x"}', coalesce_key="sync:x")
    claimed = store.claim_next()
    assert claimed is not None
    assert claimed.id == job.id
    assert claimed.status == JobStatus.RUNNING
    store.mark_succeeded(claimed.id)
    assert store.get(claimed.id).status == JobStatus.SUCCEEDED
    assert store.claim_next() is None
    db.close()


def test_coalesce_and_retry(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    a = store.enqueue("sync", coalesce_key="k", max_attempts=2)
    b = store.enqueue("sync", coalesce_key="k", max_attempts=2)
    assert a.id == b.id
    job = store.claim_next()
    assert job is not None
    store.mark_failed(job.id, "temp")
    # re-queued pending with exponential backoff — not immediately claimable
    pending = store.get(job.id)
    assert pending.status == JobStatus.PENDING
    assert pending.not_before > pending.updated_at
    future = (datetime.now(UTC) + timedelta(hours=1)).replace(microsecond=0).isoformat()
    job2 = store.claim_next(now=future)
    assert job2 is not None
    store.mark_failed(job2.id, "temp2")
    assert store.get(job2.id).status == JobStatus.FAILED
    db.close()


def test_retry_backoff_delays_claim(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from workgraph.db import retry_not_before_iso

    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    job = store.enqueue("sync", max_attempts=3)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_failed(claimed.id, "boom")
    # Immediate claim must not see the job (backoff).
    assert store.claim_next() is None
    refreshed = store.get(job.id)
    expected = retry_not_before_iso(1)
    # not_before should be ~5s ahead (allow 2s clock skew in assertion window)
    nb = datetime.fromisoformat(refreshed.not_before)
    now = datetime.now(UTC).replace(microsecond=0)
    assert nb >= now + timedelta(seconds=3)
    assert nb <= now + timedelta(seconds=10)
    assert store.claim_next(now=expected) is not None
    db.close()


def test_list_jobs(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    store.enqueue("a")
    store.enqueue("b")
    assert len(store.list_jobs()) == 2
    assert len(store.list_jobs(status=JobStatus.PENDING)) == 2
    db.close()
