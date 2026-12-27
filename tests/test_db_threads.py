# SPDX-License-Identifier: Apache-2.0
"""Threads share the daemon's one SQLite connection (2026-12-27): a commit of
the watcher thread between ``claim_next``'s BEGIN and COMMIT ended its
transaction, "cannot commit - no transaction is active" stopped the daemon."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from workgraph.db import Database, JobStatus, JobStore, Migrator


@pytest.fixture
def store(tmp_path: Path) -> JobStore:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    return JobStore(db)


class _Conn:
    """The real connection; ``after_begin`` runs after BEGIN IMMEDIATE."""

    def __init__(self, conn: sqlite3.Connection, after_begin: Any) -> None:
        self._conn, self._after = conn, after_begin

    def execute(self, sql: str, *args: Any) -> Any:
        cur = self._conn.execute(sql, *args)
        if sql == "BEGIN IMMEDIATE":
            self._after()
        return cur

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def test_another_threads_write_never_ends_a_claim(store: JobStore) -> None:
    db = store._db
    real = db.connect()
    writer = threading.Thread(target=lambda: store.enqueue("sync", coalesce_key="b"))

    def meanwhile() -> None:
        writer.start()
        writer.join(0.5)  # without the lock it writes and commits now

    db._conn = _Conn(real, meanwhile)  # type: ignore[assignment]
    try:
        assert store.claim_next() is None  # the queue was empty at BEGIN
        writer.join(5)
        assert not writer.is_alive()
    finally:
        db._conn = real
    job = store.claim_next()
    assert job is not None and job.coalesce_key == "b"
    db.close()


def test_a_failed_claim_reports_its_own_error(store: JobStore) -> None:
    """Not "cannot rollback": the error that started it."""
    db = store._db
    real = db.connect()

    def broken() -> None:
        real.execute("ROLLBACK")
        raise ValueError("first error")

    db._conn = _Conn(real, broken)  # type: ignore[assignment]
    try:
        with pytest.raises(ValueError, match="first error"):
            store.claim_next()
    finally:
        db._conn = real
        db.close()


def test_threads_claim_every_job_once(store: JobStore) -> None:
    for n in range(40):
        store.enqueue("sync", coalesce_key=str(n))
    got: list[str] = []
    errors: list[Exception] = []

    def work() -> None:
        try:
            while (job := store.claim_next()) is not None:
                got.append(job.id)
                store.mark_succeeded(job.id)
        except (KeyError, sqlite3.Error) as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert errors == [] and len(got) == len(set(got)) == 40
    assert len(store.list_jobs(status=JobStatus.SUCCEEDED)) == 40
    store._db.close()


def test_the_lock_is_reentrant_in_a_transaction(store: JobStore) -> None:
    with store._db.transaction():
        store._db.execute("DELETE FROM jobs")
    store._db.close()
