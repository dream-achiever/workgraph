# SPDX-License-Identifier: Apache-2.0
"""Tests for the worker pool."""

from __future__ import annotations

import time
from pathlib import Path

from workgraph.db import Database, JobStatus, JobStore, Migrator
from workgraph.workers import DictJobHandlers, WorkerPool


def test_worker_runs_job(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    handlers = DictJobHandlers()
    seen: list[str] = []
    handlers.register("demo", lambda job: seen.append(job.id))
    pool = WorkerPool(store=store, handlers=handlers, max_workers=2)
    job = store.enqueue("demo")
    claimed = pool.poll_once()
    assert claimed is not None
    # wait for completion
    deadline = time.time() + 2
    while store.get(job.id).status == JobStatus.RUNNING and time.time() < deadline:
        time.sleep(0.01)
    pool.shutdown(wait=True)
    assert store.get(job.id).status == JobStatus.SUCCEEDED
    assert seen == [job.id]
    db.close()


def test_worker_unknown_kind_fails(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    pool = WorkerPool(store=store, handlers=DictJobHandlers(), max_workers=1)
    job = store.enqueue("missing", max_attempts=1)
    pool.poll_once()
    pool.shutdown(wait=True)
    assert store.get(job.id).status == JobStatus.FAILED
    db.close()
