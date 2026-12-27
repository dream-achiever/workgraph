# SPDX-License-Identifier: Apache-2.0
"""SQLite orchestration store: connections, migrations, job queue."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4

from workgraph import state as _state

SCHEMA_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );

        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            coalesce_key TEXT,
            payload TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            not_before TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_error TEXT
        );

        CREATE INDEX idx_jobs_claim ON jobs (status, not_before, created_at);
        CREATE UNIQUE INDEX idx_jobs_coalesce_pending
            ON jobs (coalesce_key)
            WHERE coalesce_key IS NOT NULL AND status IN ('pending', 'running');
        """,
    ),
    (
        2,
        """
        CREATE TABLE repositories (
            id TEXT PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            git_dir TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            status TEXT NOT NULL,
            dirty INTEGER NOT NULL DEFAULT 0,
            last_seen_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX idx_repositories_status ON repositories (status);
        CREATE INDEX idx_repositories_fingerprint ON repositories (fingerprint);
        """,
    ),
    (
        3,
        """
        CREATE TABLE plugin_sync_state (
            repo_path TEXT NOT NULL,
            plugin TEXT NOT NULL,
            last_synced_sha TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (repo_path, plugin)
        );

        CREATE INDEX idx_plugin_sync_plugin ON plugin_sync_state (plugin);
        """,
    ),
    (
        4,
        """
        -- Re-key plugin_sync_state from path-only to fingerprint-aware identity
        -- (Decision 020). Fresh installs already get repo_key via this rename;
        -- path-keyed rows from migration 3 are dropped (at most one redundant
        -- re-sync until re-recorded).
        DROP TABLE IF EXISTS plugin_sync_state;
        CREATE TABLE plugin_sync_state (
            repo_key TEXT NOT NULL,
            plugin TEXT NOT NULL,
            last_synced_sha TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (repo_key, plugin)
        );
        CREATE INDEX idx_plugin_sync_plugin ON plugin_sync_state (plugin);
        """,
    ),
    (
        5,
        """
        CREATE TABLE repo_groups (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE repo_group_members (
            group_id TEXT NOT NULL REFERENCES repo_groups(id) ON DELETE CASCADE,
            repo_key TEXT NOT NULL,
            added_at TEXT NOT NULL,
            PRIMARY KEY (group_id, repo_key)
        );

        CREATE INDEX idx_repo_group_members_repo ON repo_group_members (repo_key);
        """,
    ),
    (
        6,
        """
        CREATE TABLE cross_repo_edges (
            id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL REFERENCES repo_groups(id) ON DELETE CASCADE,
            edge_type TEXT NOT NULL,
            src_repo_key TEXT NOT NULL,
            src_ref TEXT NOT NULL,
            dst_repo_key TEXT NOT NULL,
            dst_ref TEXT NOT NULL,
            confidence REAL NOT NULL DEFAULT 1.0,
            evidence TEXT NOT NULL DEFAULT '{}',
            computed_at TEXT NOT NULL,
            UNIQUE (group_id, edge_type, src_repo_key, src_ref, dst_repo_key, dst_ref)
        );
        CREATE INDEX idx_cross_repo_edges_src
            ON cross_repo_edges (src_repo_key, edge_type);
        CREATE INDEX idx_cross_repo_edges_dst
            ON cross_repo_edges (dst_repo_key, edge_type);
        """,
    ),
    (
        7,
        """
        -- ADR-0032 Surface A: generation counter for atomic cross_repo_edges
        -- publish. One live snapshot per group still (no retained history);
        -- `generation` lets a caller detect a torn-write window rather than
        -- prevent it via versioned rows.
        ALTER TABLE repo_groups ADD COLUMN generation INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE cross_repo_edges ADD COLUMN generation INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        8,
        """
        -- ADR-0032 Surface B: environment = cross-repo branch pairing.
        -- Members are pinned to a declared branch (unlike repo_group_members,
        -- which only names a repo_key); different from repo_groups, which
        -- has no branch dimension at all.
        CREATE TABLE environments (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE environment_members (
            environment_id TEXT NOT NULL REFERENCES environments(id) ON DELETE CASCADE,
            repo_key TEXT NOT NULL,
            expected_branch TEXT NOT NULL,
            added_at TEXT NOT NULL,
            PRIMARY KEY (environment_id, repo_key)
        );

        CREATE INDEX idx_environment_members_repo
            ON environment_members (repo_key);
        """,
    ),
    (
        9,
        """
        -- ADR-0032 Surface B: typed shared-infrastructure nodes (Mongo
        -- collection, Kafka topic) so blast radius can cross a repo boundary
        -- via a shared resource, not only a direct cross_repo_edges row.
        -- identity_key definition: Investigation 013 (host/database-qualified,
        -- sorted+deduped host list — never the resource name alone).
        CREATE TABLE datasources (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            identity_key TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );

        CREATE TABLE datasource_references (
            id TEXT PRIMARY KEY,
            datasource_id TEXT NOT NULL REFERENCES datasources(id) ON DELETE CASCADE,
            repo_key TEXT NOT NULL,
            symbol_ref TEXT NOT NULL,
            evidence TEXT NOT NULL DEFAULT '{}',
            computed_at TEXT NOT NULL,
            UNIQUE (datasource_id, repo_key, symbol_ref)
        );

        CREATE INDEX idx_datasource_references_datasource
            ON datasource_references (datasource_id);
        CREATE INDEX idx_datasource_references_repo
            ON datasource_references (repo_key);
        """,
    ),
    (
        10,
        """
        -- ADR-0033 Phase A: local-only tool-call logging. Append-only — no
        -- status column, no transitions. A call either completes or doesn't,
        -- synchronously within the MCP handler; unlike `jobs`, there is no
        -- retry/backoff/coalesce concept for a single completed invocation.
        -- cross_repo_hit is NULL for tools with no cross-repo dimension
        -- (workgraph_search, workgraph_affected_tests), distinct from 0
        -- (a cross-repo-aware call that found no hop).
        CREATE TABLE tool_call_log (
            id TEXT PRIMARY KEY,
            tool TEXT NOT NULL,
            called_at TEXT NOT NULL,
            group_name TEXT,
            duration_ms REAL NOT NULL,
            ok INTEGER NOT NULL,
            response_bytes INTEGER NOT NULL,
            cross_repo_hit INTEGER
        );

        CREATE INDEX idx_tool_call_log_called_at ON tool_call_log (called_at);
        """,
    ),
    (
        11,
        """
        -- ADR-0036 Option (a), reset policy (a1): persisted cross-row
        -- failure history keyed by coalesce_key, so a cycling repo's
        -- failure history survives enqueue_debounced's cancel+INSERT
        -- coalesce reset (unlike `jobs` rows, which get a fresh
        -- attempts=0 row on every re-signal). failure_count resets to 0
        -- (row deleted) on the next mark_succeeded for the same
        -- coalesce_key -- never a time-based decay, to avoid the (a3)
        -- determinism tension the ADR flags.
        CREATE TABLE job_failure_trends (
            coalesce_key TEXT PRIMARY KEY,
            failure_count INTEGER NOT NULL DEFAULT 0,
            first_failed_at TEXT NOT NULL,
            last_failed_at TEXT NOT NULL
        );
        """,
    ),
    (
        12,
        """
        -- ADR-0052: checkout roles and pinned refs. One row per checkout the
        -- developer gave a role or pinned; every other checkout is a
        -- 'developer' checkout by default. ``evidence`` is the developer's
        -- or agent's citation for why this ref is deployed (a pipeline id,
        -- a release note); workgraph never fetches it from CI.
        CREATE TABLE checkouts (
            path TEXT PRIMARY KEY,
            repo_path TEXT NOT NULL,
            name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'developer',
            ref TEXT,
            pinned_sha TEXT,
            evidence TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX idx_checkouts_repo ON checkouts (repo_path);
        """,
    ),
)


class JobStatus(StrEnum):
    """Lifecycle states for durable jobs."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Job:
    """Job record returned to workers."""

    id: str
    kind: str
    payload: str
    status: JobStatus
    attempts: int
    max_attempts: int
    coalesce_key: str | None
    not_before: str
    created_at: str
    updated_at: str
    last_error: str | None


@dataclass(frozen=True, slots=True)
class JobFailureTrend:
    """Persisted cross-row failure history for one ``coalesce_key`` (ADR-0036).

    Survives ``enqueue_debounced``'s cancel+INSERT coalesce reset, unlike
    ``jobs.attempts`` which resets to 0 on every fresh row for the same key.
    ``failure_count`` resets to 0 (row deleted) on the next
    ``mark_succeeded`` for the same ``coalesce_key`` -- reset policy (a1).
    """

    coalesce_key: str
    failure_count: int
    first_failed_at: str
    last_failed_at: str


def utcnow_iso() -> str:
    """UTC timestamp string used for job/repo persistence."""
    return datetime.now(UTC).replace(microsecond=0).isoformat()


# Back-compat alias for internal call sites.
_utcnow = utcnow_iso

# Retry backoff: 5s, 10s, 20s, … capped at 5 minutes (Decision 020 retries).
_RETRY_BACKOFF_BASE_SECONDS = 5.0
_RETRY_BACKOFF_MAX_SECONDS = 300.0


def retry_not_before_iso(attempts: int, *, now: datetime | None = None) -> str:
    """ISO ``not_before`` for the next retry after ``attempts`` failures so far.

    ``attempts`` is the job's attempt counter after the failed claim (1 on first
    failure). Delay is ``min(cap, base * 2**(attempts-1))``.
    """
    current = now if now is not None else datetime.now(UTC)
    current = current.replace(microsecond=0)
    exp = max(0, attempts - 1)
    delay = min(
        _RETRY_BACKOFF_MAX_SECONDS,
        _RETRY_BACKOFF_BASE_SECONDS * (2**exp),
    )
    return (current + timedelta(seconds=delay)).isoformat()


class Database:
    """Thin SQLite wrapper with WAL and foreign keys enabled. Threads share
    one connection: a statement holds ``lock``, else another thread's commit ends
    its transaction ("cannot commit - no transaction is active")."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._conn: sqlite3.Connection | None = None
        self.lock = threading.RLock()

    def connect(self) -> sqlite3.Connection:
        """Open (or return) the shared connection."""
        with self.lock:
            if self._conn is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                conn = _state.connect(self.path, check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                self._conn = conn
            return self._conn

    def close(self) -> None:
        """Close the connection if open."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        """Execute a statement and commit."""
        with self.lock:
            cur = self.connect().execute(sql, params)
            self.connect().commit()
        return cur

    def executescript(self, script: str) -> None:
        """Execute a multi-statement script and commit."""
        with self.lock:
            self.connect().executescript(script)
            self.connect().commit()

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        """Fetch all rows for a query."""
        with self.lock:
            return list(self.connect().execute(sql, params))

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run multiple statements as one atomic commit; rollback on error.

        Unlike ``execute()`` (commits per call), statements run against the
        yielded connection are not visible to other readers until the block
        exits (ADR-0032 Surface A: ``cross_repo_edges`` generation publish).
        """
        with self.lock:
            conn = self.connect()
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    @contextmanager
    def read_transaction(self) -> Iterator[sqlite3.Connection]:
        """Pin every read in the block to one point-in-time snapshot.

        Python's ``sqlite3`` module only auto-opens an implicit transaction
        before a write statement, never before a bare ``SELECT`` — so without
        an explicit ``BEGIN``, each read in a multi-read call could observe a
        *different* commit if a writer publishes in between (ADR-0032
        "generation pinning", mechanism (a): rely on WAL snapshot isolation
        rather than compare-and-warn; ``tests/test_generation_pinning.py``).
        """
        with self.lock:
            conn = self.connect()
            conn.execute("BEGIN")
            try:
                yield conn
            finally:
                conn.execute("COMMIT")


class Migrator:
    """Apply ordered SQL migrations recorded in ``schema_migrations``."""

    def __init__(
        self,
        database: Database,
        migrations: tuple[tuple[int, str], ...] = SCHEMA_MIGRATIONS,
    ) -> None:
        self._db = database
        self._migrations = migrations

    def current_version(self) -> int:
        """Return the latest applied migration version (0 if none)."""
        conn = self._db.connect()
        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
            ).fetchone()
        except sqlite3.OperationalError:
            return 0
        return int(row["v"]) if row is not None else 0

    def migrate(self) -> int:
        """Apply pending migrations; return resulting schema version."""
        conn = self._db.connect()
        applied = self._applied_versions(conn)
        for version, script in self._migrations:
            if version in applied:
                continue
            conn.executescript(script)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (version, _utcnow()),
            )
            conn.commit()
            applied.add(version)
        return self.current_version()

    def _applied_versions(self, conn: sqlite3.Connection) -> set[int]:
        try:
            rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        except sqlite3.OperationalError:
            return set()
        return {int(r["version"] if isinstance(r, sqlite3.Row) else r[0]) for r in rows}


class JobStore:
    """Durable job queue backed by SQLite (ADR-0005)."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def enqueue(
        self,
        kind: str,
        *,
        payload: str = "{}",
        coalesce_key: str | None = None,
        max_attempts: int = 3,
        not_before: str | None = None,
    ) -> Job:
        """Insert a pending job or return the existing coalesced pending/running job."""
        if coalesce_key is not None:
            existing = self._db.fetchall(
                """
                SELECT * FROM jobs
                WHERE coalesce_key = ? AND status IN ('pending', 'running')
                LIMIT 1
                """,
                (coalesce_key,),
            )
            if existing:
                return _row_to_job(existing[0])

        now = _utcnow()
        job_id = str(uuid4())
        self._db.execute(
            """
            INSERT INTO jobs (
                id, kind, coalesce_key, payload, status, attempts, max_attempts,
                not_before, created_at, updated_at, last_error
            ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, NULL)
            """,
            (
                job_id,
                kind,
                coalesce_key,
                payload,
                JobStatus.PENDING.value,
                max_attempts,
                not_before or now,
                now,
                now,
            ),
        )
        return self.get(job_id)

    def get(self, job_id: str) -> Job:
        """Fetch a job by id."""
        rows = self._db.fetchall("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if not rows:
            raise KeyError(job_id)
        return _row_to_job(rows[0])

    def claim_next(self, *, now: str | None = None) -> Job | None:
        """Atomically claim the next runnable pending job."""
        with self._db.lock:
            job_id = self._claim(self._db.connect(), now or _utcnow())
        return None if job_id is None else self.get(job_id)

    def _claim(self, conn: sqlite3.Connection, now: str) -> str | None:
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM jobs
                WHERE status = ? AND not_before <= ?
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (JobStatus.PENDING.value, now),
            ).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return None
            job_id = row["id"]
            attempts = int(row["attempts"]) + 1
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, attempts = ?, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.RUNNING.value, attempts, now, job_id),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.rollback()  # no error when no transaction is open
            raise
        return str(job_id)

    def mark_succeeded(self, job_id: str) -> None:
        """Mark job as succeeded; resets any failure trend for its key (ADR-0036 a1)."""
        job = self.get(job_id)
        self._set_status(job_id, JobStatus.SUCCEEDED)
        if job.coalesce_key is not None:
            self._db.execute(
                "DELETE FROM job_failure_trends WHERE coalesce_key = ?",
                (job.coalesce_key,),
            )

    def mark_failed(self, job_id: str, error: str) -> None:
        """Mark job failed, or re-queue pending with exponential backoff.

        Records a failure trend (ADR-0036) on *every* call, not only the
        terminal-FAILED transition: the residual gap this fixes is a job
        that fails once, goes to a backoff-pending retry, and then has that
        pending row cancelled by ``enqueue_debounced`` before it ever
        exhausts retries into terminal FAILED — the row-local ``attempts``
        counter resets to 0 on the fresh row either way, so only a trend
        recorded on every attempt (not just the terminal one) survives that
        reset with any memory of the prior failure.
        """
        job = self.get(job_id)
        now = _utcnow()
        if job.coalesce_key is not None:
            self._record_failure_trend(job.coalesce_key, now)
        if job.attempts < job.max_attempts:
            not_before = retry_not_before_iso(job.attempts)
            self._db.execute(
                """
                UPDATE jobs
                SET status = ?, last_error = ?, updated_at = ?, not_before = ?
                WHERE id = ?
                """,
                (JobStatus.PENDING.value, error, now, not_before, job_id),
            )
            return
        self._db.execute(
            """
            UPDATE jobs
            SET status = ?, last_error = ?, updated_at = ?
            WHERE id = ?
            """,
            (JobStatus.FAILED.value, error, now, job_id),
        )

    def _record_failure_trend(self, coalesce_key: str, now: str) -> None:
        """Upsert ``job_failure_trends`` on a terminal FAILED transition (ADR-0036)."""
        self._db.execute(
            """
            INSERT INTO job_failure_trends
                (coalesce_key, failure_count, first_failed_at, last_failed_at)
            VALUES (?, 1, ?, ?)
            ON CONFLICT(coalesce_key) DO UPDATE SET
                failure_count = failure_count + 1,
                last_failed_at = excluded.last_failed_at
            """,
            (coalesce_key, now, now),
        )

    def get_failure_trend(self, coalesce_key: str) -> JobFailureTrend | None:
        """Fetch the persisted failure trend for ``coalesce_key``, if any."""
        rows = self._db.fetchall(
            "SELECT * FROM job_failure_trends WHERE coalesce_key = ?",
            (coalesce_key,),
        )
        if not rows:
            return None
        return _row_to_trend(rows[0])

    def list_failure_trends(self) -> list[JobFailureTrend]:
        """List all persisted failure trends, most recently failed first."""
        rows = self._db.fetchall(
            "SELECT * FROM job_failure_trends ORDER BY last_failed_at DESC"
        )
        return [_row_to_trend(r) for r in rows]

    def list_jobs(self, *, status: JobStatus | None = None) -> list[Job]:
        """List jobs, optionally filtered by status."""
        if status is None:
            rows = self._db.fetchall("SELECT * FROM jobs ORDER BY created_at")
        else:
            rows = self._db.fetchall(
                "SELECT * FROM jobs WHERE status = ? ORDER BY created_at",
                (status.value,),
            )
        return [_row_to_job(r) for r in rows]

    def cancel_pending(self, coalesce_key: str) -> int:
        """Cancel pending jobs for ``coalesce_key``. Returns rows updated."""
        cur = self._db.execute(
            """
            UPDATE jobs
            SET status = ?, updated_at = ?
            WHERE coalesce_key = ? AND status = ?
            """,
            (
                JobStatus.CANCELLED.value,
                _utcnow(),
                coalesce_key,
                JobStatus.PENDING.value,
            ),
        )
        return int(cur.rowcount)

    def has_running(self, coalesce_key: str) -> bool:
        """Return True if a running job exists for ``coalesce_key``."""
        rows = self._db.fetchall(
            """
            SELECT 1 FROM jobs
            WHERE coalesce_key = ? AND status = ?
            LIMIT 1
            """,
            (coalesce_key, JobStatus.RUNNING.value),
        )
        return bool(rows)

    def enqueue_debounced(
        self,
        kind: str,
        *,
        coalesce_key: str,
        not_before: str,
        payload: str = "{}",
        max_attempts: int = 3,
    ) -> Job:
        """Cancel any pending job for ``coalesce_key``, then enqueue a new one.

        If a job with this key is already **running**, returns that running job
        without enqueueing a duplicate (caller should mark the repo dirty).
        """
        if self.has_running(coalesce_key):
            rows = self._db.fetchall(
                """
                SELECT * FROM jobs
                WHERE coalesce_key = ? AND status = ?
                LIMIT 1
                """,
                (coalesce_key, JobStatus.RUNNING.value),
            )
            return _row_to_job(rows[0])
        self.cancel_pending(coalesce_key)
        return self.enqueue(
            kind,
            payload=payload,
            coalesce_key=coalesce_key,
            max_attempts=max_attempts,
            not_before=not_before,
        )

    def _set_status(self, job_id: str, status: JobStatus) -> None:
        self._db.execute(
            "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
            (status.value, _utcnow(), job_id),
        )

    def purge_resolved(self) -> int:
        """Delete superseded terminal rows; return the number deleted.

        ``jobs`` never prunes itself (unlike ``tool_call_log``), so a
        repo's full retry/failure history piles up forever — including
        rows a later, successful run has already superseded. This keeps
        each ``coalesce_key``'s single most recent row (whatever its
        status — the live signal ``doctor``/R34 depend on) and deletes
        older ``succeeded``/``failed``/``cancelled`` rows behind it.
        Rows with no ``coalesce_key`` aren't grouped by anything, so
        aren't touched here.

        Tiebreak note: ``updated_at`` has only second-level precision
        (``utcnow_iso`` zeroes microseconds), so two rows for the same key
        can share a timestamp within one coalesce/retry sequence (exactly
        this method's own test fixtures do). ``rowid`` (SQLite's implicit,
        monotonically-increasing insert order — this table isn't ``WITHOUT
        ROWID``) breaks the tie correctly for that case: an ``UPDATE``
        never changes a row's ``rowid``, so a freshly ``INSERT``ed
        replacement (e.g. ``enqueue_debounced``'s fresh row) always sorts
        after the older row it replaced, even when both now show the same
        ``updated_at`` second.
        """
        cur = self._db.execute("""
            DELETE FROM jobs
            WHERE coalesce_key IS NOT NULL
              AND status IN ('succeeded', 'failed', 'cancelled')
              AND rowid NOT IN (
                  SELECT rowid FROM (
                      SELECT rowid,
                             ROW_NUMBER() OVER (
                                 PARTITION BY coalesce_key
                                 ORDER BY updated_at DESC, rowid DESC
                             ) AS rn
                      FROM jobs
                      WHERE coalesce_key IS NOT NULL
                  )
                  WHERE rn = 1
              )
            """)
        return cur.rowcount


def _row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        id=str(row["id"]),
        kind=str(row["kind"]),
        payload=str(row["payload"]),
        status=JobStatus(str(row["status"])),
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        coalesce_key=row["coalesce_key"],
        not_before=str(row["not_before"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        last_error=row["last_error"],
    )


def _row_to_trend(row: sqlite3.Row) -> JobFailureTrend:
    return JobFailureTrend(
        coalesce_key=str(row["coalesce_key"]),
        failure_count=int(row["failure_count"]),
        first_failed_at=str(row["first_failed_at"]),
        last_failed_at=str(row["last_failed_at"]),
    )


def iter_migrations() -> Iterator[tuple[int, str]]:
    """Yield built-in migrations (for introspection/tests)."""
    yield from SCHEMA_MIGRATIONS
