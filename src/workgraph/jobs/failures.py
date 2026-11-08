# SPDX-License-Identifier: Apache-2.0
"""Group, retry and clear failed jobs (plan item E3).

A repo whose sync keeps failing leaves one terminal ``failed`` row per
attempt cycle. On a real install one repo left 105 rows behind 6 coalesce
keys, and ``workgraph doctor`` printed them one by one. This module answers
the questions a developer actually has:

- **what is failing, and why** — rows grouped by repo, job kind and *cause*
  (a coarse class read from the stored error: timeout, corrupt index, tool
  missing, plugin exit, …);
- **retry it** — the newest failed row per coalesce key goes back to
  ``pending`` with a fresh attempt budget; older failed rows of that key
  are dropped because the retry supersedes them;
- **forget it** — delete failed rows (optionally only older than N days)
  and the failure trends of keys left with no failed row.

Everything is plain SQL on the ``jobs`` / ``job_failure_trends`` tables, so
it works while the daemon runs (SQLite WAL; short transactions).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from workgraph.db import Database

CAUSE_TIMEOUT = "timeout"
CAUSE_CORRUPT_INDEX = "corrupt_index"
CAUSE_TOOL_MISSING = "tool_missing"
CAUSE_PATH_MISSING = "path_missing"
CAUSE_PLUGIN_EXIT = "plugin_exit"
CAUSE_OTHER = "other"

# Checked in order; the first match wins.
_CAUSE_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (CAUSE_TIMEOUT, ("timed out",)),
    (
        CAUSE_CORRUPT_INDEX,
        (
            "no such table",
            "no such column",
            "database disk image is malformed",
            "file is not a database",
            "sqlite_corrupt",
        ),
    ),
    (CAUSE_TOOL_MISSING, ("failed to execute", "not found on path")),
    (CAUSE_PATH_MISSING, ("is not a directory", "no such file or directory")),
    (CAUSE_PLUGIN_EXIT, ("exited with",)),
)
SAMPLE_LIMIT = 160


@dataclass(frozen=True, slots=True)
class FailureGroup:
    repo_path: str | None
    kind: str
    cause: str
    count: int
    last_failed_at: str
    sample_error: str


def classify_error(error: str | None) -> str:
    """Coarse cause of a stored ``last_error`` (JSON or plain text)."""
    text = (error or "").lower()
    for cause, markers in _CAUSE_MARKERS:
        if any(m in text for m in markers):
            return cause
    return CAUSE_OTHER


def sample_error(error: str | None) -> str:
    """The most specific one-line message in a stored ``last_error``.

    ``repo.sync`` stores ``{"message": ..., "plugins": [{"error",
    "stderr"}, ...]}``; the failing plugin's own error (plus its stderr's
    first line) says more than the generic message.
    """
    if not error:
        return ""
    try:
        data: Any = json.loads(error)
    except ValueError:
        data = None
    if isinstance(data, dict):
        for plugin in data.get("plugins") or []:
            if isinstance(plugin, dict) and not plugin.get("ok", True):
                parts = [str(plugin.get("name", "")), str(plugin.get("error", ""))]
                stderr = str(plugin.get("stderr") or "").strip().splitlines()
                if stderr:
                    parts.append(stderr[0])
                return _clip(": ".join(p for p in parts if p))
        return _clip(str(data.get("message", error)))
    return _clip(error.strip().splitlines()[0] if error.strip() else "")


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= SAMPLE_LIMIT else text[: SAMPLE_LIMIT - 1] + "…"


def _payload_path(payload: str | None) -> str | None:
    try:
        data = json.loads(payload or "")
    except ValueError:
        return None
    value = data.get("path") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def group_failures(rows: Iterable[Any]) -> list[FailureGroup]:
    """Group ``jobs`` rows (needs ``payload``, ``kind``, ``last_error``,
    ``updated_at``) by repo, kind and cause; most recent group first."""
    groups: dict[tuple[str | None, str, str], list[Any]] = {}
    for row in rows:
        key = (
            _payload_path(row["payload"]),
            str(row["kind"]),
            classify_error(row["last_error"]),
        )
        groups.setdefault(key, []).append(row)
    out = []
    for (repo, kind, cause), members in groups.items():
        newest = max(members, key=lambda r: str(r["updated_at"]))
        out.append(
            FailureGroup(
                repo_path=repo,
                kind=kind,
                cause=cause,
                count=len(members),
                last_failed_at=str(newest["updated_at"]),
                sample_error=sample_error(newest["last_error"]),
            )
        )
    return sorted(out, key=lambda g: g.last_failed_at, reverse=True)


def _repo_clause(repo: str | None) -> tuple[str, tuple[str, ...]]:
    """SQL filter for ``--repo``: an exact path, or a repo folder name."""
    if repo is None:
        return "", ()
    as_path = Path(repo).expanduser()
    if as_path.is_absolute() or as_path.exists():
        return " AND json_extract(payload, '$.path') = ?", (str(as_path.resolve()),)
    return (
        " AND (json_extract(payload, '$.path') = ? "
        "OR json_extract(payload, '$.path') LIKE ?)",
        (repo, f"%/{repo}"),
    )


def load_failure_groups(db: Database, *, repo: str | None = None) -> list[FailureGroup]:
    where, params = _repo_clause(repo)
    rows = db.fetchall(
        "SELECT payload, kind, last_error, updated_at FROM jobs "
        f"WHERE status = 'failed'{where}",
        params,
    )
    return group_failures(rows)


def _cutoff_iso(older_than_days: float, now: datetime | None) -> str:
    moment = (now or datetime.now(UTC)) - timedelta(days=older_than_days)
    return moment.replace(microsecond=0).isoformat()


def clear_failed(
    db: Database,
    *,
    repo: str | None = None,
    older_than_days: float | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
) -> int:
    """Delete failed rows; returns how many were (or would be) deleted.

    A key's failure trend is deleted too once no failed row of it is left,
    so ``doctor`` stops reporting a failure the developer chose to forget.
    """
    where, params = _repo_clause(repo)
    if older_than_days is not None:
        where += " AND updated_at < ?"
        params = (*params, _cutoff_iso(older_than_days, now))
    selector = f"FROM jobs WHERE status = 'failed'{where}"
    rows = db.fetchall(f"SELECT id, coalesce_key {selector}", params)
    if dry_run or not rows:
        return len(rows)
    keys = {r["coalesce_key"] for r in rows if r["coalesce_key"] is not None}
    with db.transaction() as conn:
        conn.execute(f"DELETE {selector}", params)
        for key in keys:
            left = conn.execute(
                "SELECT 1 FROM jobs WHERE status = 'failed' AND coalesce_key = ? "
                "LIMIT 1",
                (key,),
            ).fetchone()
            if left is None:
                conn.execute(
                    "DELETE FROM job_failure_trends WHERE coalesce_key = ?", (key,)
                )
    return len(rows)


def retry_failed(
    db: Database, *, repo: str | None = None, now: datetime | None = None
) -> int:
    """Re-queue the newest failed row of each coalesce key; return count.

    The row goes back to ``pending`` with ``attempts = 0`` and runs at once.
    Older failed rows of the same key are deleted (the retry supersedes
    them). A key that already has a pending or running job is skipped: the
    daemon is retrying it anyway. Rows without a coalesce key are retried
    individually.
    """
    where, params = _repo_clause(repo)
    stamp = (now or datetime.now(UTC)).replace(microsecond=0).isoformat()
    rows = db.fetchall(
        "SELECT rowid AS rid, id, coalesce_key, updated_at FROM jobs "
        f"WHERE status = 'failed'{where} ORDER BY updated_at DESC, rowid DESC",
        params,
    )
    newest: dict[str, Any] = {}
    singles: list[Any] = []
    for row in rows:
        key = row["coalesce_key"]
        if key is None:
            singles.append(row)
        elif key not in newest:
            newest[key] = row
    retried = 0
    with db.transaction() as conn:
        for key, row in newest.items():
            busy = conn.execute(
                "SELECT 1 FROM jobs WHERE coalesce_key = ? "
                "AND status IN ('pending', 'running') LIMIT 1",
                (key,),
            ).fetchone()
            if busy is not None:
                continue
            conn.execute(
                "DELETE FROM jobs WHERE coalesce_key = ? AND status = 'failed' "
                "AND id != ?",
                (key, row["id"]),
            )
            retried += _requeue(conn, row["id"], stamp)
        for row in singles:
            retried += _requeue(conn, row["id"], stamp)
    return retried


def _requeue(conn: Any, job_id: str, stamp: str) -> int:
    cur = conn.execute(
        "UPDATE jobs SET status = 'pending', attempts = 0, not_before = ?, "
        "updated_at = ? WHERE id = ? AND status = 'failed'",
        (stamp, stamp, job_id),
    )
    return int(cur.rowcount)
