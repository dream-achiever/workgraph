# SPDX-License-Identifier: Apache-2.0
"""Tests for SQLite database, migrations, and job store."""

from __future__ import annotations

from pathlib import Path

from devgraph.db import Database, JobStatus, JobStore, Migrator, iter_migrations


def test_migrate_and_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    migrator = Migrator(db)
    assert migrator.current_version() == 0
    assert migrator.migrate() >= 4
    assert migrator.migrate() >= 4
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
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    a = store.enqueue("sync", coalesce_key="k", max_attempts=2)
    b = store.enqueue("sync", coalesce_key="k", max_attempts=2)
    assert a.id == b.id
    job = store.claim_next()
    assert job is not None
    store.mark_failed(job.id, "temp")
    # re-queued pending
    assert store.get(job.id).status == JobStatus.PENDING
    job2 = store.claim_next()
    assert job2 is not None
    store.mark_failed(job2.id, "temp2")
    assert store.get(job2.id).status == JobStatus.FAILED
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
