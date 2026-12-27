# SPDX-License-Identifier: Apache-2.0
"""Give interrupted jobs back to the queue when the daemon starts (ADR-0114)."""

from __future__ import annotations

from workgraph.db import Database, JobStatus, utcnow_iso


def requeue_interrupted(database: Database) -> int:
    """Set every ``running`` job back to ``pending``; return how many.

    Call only while holding the data dir's instance lock: then no other daemon
    can be running a job, so a ``running`` row was left by a daemon that was
    killed (launchd gives it 20 s to stop, a sync can take minutes). Such a row
    is never finished by anyone, and while it exists every later signal for the
    same repo only sets its ``dirty`` flag, so the repo is never indexed again.
    """
    now = utcnow_iso()
    cur = database.execute(
        "UPDATE jobs SET status = ?, not_before = ?, updated_at = ? WHERE status = ?",
        (JobStatus.PENDING.value, now, now, JobStatus.RUNNING.value),
    )
    return int(cur.rowcount)
