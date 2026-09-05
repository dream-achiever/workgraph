# SPDX-License-Identifier: Apache-2.0
"""Tests for SQLite database, migrations, and job store."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.db import Database, JobStatus, JobStore, Migrator, iter_migrations


def test_migrate_and_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    migrator = Migrator(db)
    assert migrator.current_version() == 0
    assert migrator.migrate() >= 6
    assert migrator.migrate() >= 6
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


def test_mark_failed_records_failure_trend(tmp_path: Path) -> None:
    """ADR-0036 Option (a): a terminal FAILED transition upserts
    ``job_failure_trends`` keyed by ``coalesce_key``."""
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    job = store.enqueue("sync", coalesce_key="k", max_attempts=1)
    claimed = store.claim_next()
    assert claimed is not None
    assert claimed.id == job.id
    store.mark_failed(claimed.id, "boom")
    assert store.get(claimed.id).status == JobStatus.FAILED

    trend = store.get_failure_trend("k")
    assert trend is not None
    assert trend.failure_count == 1
    assert trend.first_failed_at == trend.last_failed_at
    db.close()


def test_failure_trend_survives_pending_reset_before_terminal(tmp_path: Path) -> None:
    """The residual gap ADR-0036 actually fixes: a job fails once (attempts=1
    of 3, re-queued PENDING with backoff — never reaches terminal FAILED),
    then enqueue_debounced cancels that pending row before backoff expires
    and inserts a fresh attempts=0 row. The trend must still show it failed,
    even though no row anywhere reaches ``JobStatus.FAILED``."""
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    store.enqueue("sync", coalesce_key="k", max_attempts=3)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_failed(claimed.id, "boom")
    assert store.get(claimed.id).status == JobStatus.PENDING

    trend = store.get_failure_trend("k")
    assert trend is not None
    assert trend.failure_count == 1

    fresh = store.enqueue_debounced(
        "sync", coalesce_key="k", not_before="2026-01-01T00:00:00", max_attempts=3
    )
    assert fresh.attempts == 0
    assert store.get(claimed.id).status == JobStatus.CANCELLED
    # No row anywhere ever reached terminal FAILED...
    assert all(j.status != JobStatus.FAILED for j in store.list_jobs())
    # ...yet the trend still remembers the prior failure.
    assert store.get_failure_trend("k") is not None
    assert store.get_failure_trend("k").failure_count == 1
    db.close()


def test_failure_trend_survives_enqueue_debounced_reset(tmp_path: Path) -> None:
    """The residual gap ADR-0036 fixes: enqueue_debounced replaces the FAILED
    row with a fresh attempts=0 row for the same coalesce_key, but the
    persisted trend must still show the prior failure(s)."""
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    job = store.enqueue("sync", coalesce_key="k", max_attempts=1)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_failed(claimed.id, "boom #1")
    assert store.get(job.id).status == JobStatus.FAILED

    fresh = store.enqueue_debounced(
        "sync", coalesce_key="k", not_before="2026-01-01T00:00:00", max_attempts=1
    )
    assert fresh.id != job.id
    assert fresh.attempts == 0
    # The old FAILED row is untouched by the coalesce reset...
    assert store.get(job.id).status == JobStatus.FAILED
    # ...but the trend (unlike attempts) survives the reset.
    trend = store.get_failure_trend("k")
    assert trend is not None
    assert trend.failure_count == 1

    claimed2 = store.claim_next(now="2026-01-01T00:00:00")
    assert claimed2 is not None
    store.mark_failed(claimed2.id, "boom #2")
    trend2 = store.get_failure_trend("k")
    assert trend2 is not None
    assert trend2.failure_count == 2
    assert trend2.first_failed_at == trend.first_failed_at
    db.close()


def test_mark_succeeded_resets_failure_trend(tmp_path: Path) -> None:
    """Reset policy (a1): a subsequent success for the same coalesce_key
    clears the persisted trend entirely."""
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    store.enqueue("sync", coalesce_key="k", max_attempts=1)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_failed(claimed.id, "boom")
    assert store.get_failure_trend("k") is not None

    fresh = store.enqueue_debounced(
        "sync", coalesce_key="k", not_before="2026-01-01T00:00:00", max_attempts=1
    )
    claimed2 = store.claim_next(now="2026-01-01T00:00:00")
    assert claimed2 is not None
    assert claimed2.id == fresh.id
    store.mark_succeeded(claimed2.id)

    assert store.get_failure_trend("k") is None
    db.close()


def test_jobs_without_coalesce_key_do_not_record_trends(tmp_path: Path) -> None:
    """Nothing to survive a coalesce reset for a job with no coalesce_key —
    ``mark_failed`` must not attempt to key a trend row on ``None``."""
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    job = store.enqueue("sync", max_attempts=1)
    claimed = store.claim_next()
    assert claimed is not None
    assert claimed.id == job.id
    store.mark_failed(claimed.id, "boom")
    assert store.list_failure_trends() == []
    db.close()


def test_purge_resolved_keeps_latest_row_per_key_deletes_older_terminal(
    tmp_path: Path,
) -> None:
    """Only superseded terminal rows go — the latest row for each
    ``coalesce_key`` survives regardless of its own status."""
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)

    old_failed = store.enqueue("sync", coalesce_key="k", max_attempts=1)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_failed(claimed.id, "boom")
    assert store.get(old_failed.id).status == JobStatus.FAILED

    latest = store.enqueue_debounced(
        "sync", coalesce_key="k", not_before="2026-01-01T00:00:00", max_attempts=1
    )
    claimed2 = store.claim_next(now="2026-01-01T00:00:00")
    assert claimed2 is not None
    assert claimed2.id == latest.id
    store.mark_succeeded(claimed2.id)

    deleted = store.purge_resolved()
    assert deleted == 1
    with pytest.raises(KeyError):
        store.get(old_failed.id)
    assert store.get(latest.id).status == JobStatus.SUCCEEDED
    db.close()


def test_purge_resolved_ignores_jobs_without_coalesce_key(tmp_path: Path) -> None:
    """No grouping key means no notion of 'superseded' — leave these alone."""
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    job = store.enqueue("sync", max_attempts=1)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_succeeded(claimed.id)

    assert store.purge_resolved() == 0
    assert store.get(job.id).status == JobStatus.SUCCEEDED
    db.close()


def test_purge_resolved_does_not_touch_pending_or_running(tmp_path: Path) -> None:
    """A currently in-flight row is never the thing being purged, even if
    an older terminal row for the same key exists behind it."""
    from datetime import UTC, datetime, timedelta

    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    old = store.enqueue("sync", coalesce_key="k", max_attempts=1)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_succeeded(claimed.id)

    # A real future timestamp (not a fixed past literal): claim_next's
    # `now` becomes this row's `updated_at`, and it must sort after
    # `old`'s real-`_utcnow()` timestamp for this test to mean anything.
    future = (datetime.now(UTC) + timedelta(hours=1)).replace(microsecond=0).isoformat()
    running = store.enqueue_debounced(
        "sync", coalesce_key="k", not_before=future, max_attempts=1
    )
    claim2 = store.claim_next(now=future)
    assert claim2 is not None
    assert claim2.id == running.id
    assert claim2.status == JobStatus.RUNNING

    deleted = store.purge_resolved()
    assert deleted == 1
    with pytest.raises(KeyError):
        store.get(old.id)
    assert store.get(running.id).status == JobStatus.RUNNING
    db.close()
