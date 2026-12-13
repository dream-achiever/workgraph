# SPDX-License-Identifier: Apache-2.0
"""LeetCode pages stored wrong before the reader was fixed (ADR-0077 §39).

The site doctor's unread audit (2026-12-13) found two reader faults on
leetcode.com:

- a solution post (``/problems/<slug>/solutions/<id>/``) was read as the
  problem's statement (348 characters instead of the 11,895-character post);
- a post's emoji stayed escaped (``\\uD83D\\uDD25``) in its text.

``bookmarks_readers.leetcode`` reads both right now. This queues the pages
stored before that fix to be read again, once per index (as a re-read, so
the 30-day freshness does not skip them).
"""

from __future__ import annotations

import sqlite3

from workgraph.agents.study.siteindex_refresh import VIA as REREAD

HOST = "leetcode.com"
META = "leetcode_misread_reread"  # day the misread pages were queued


def requeue_misread(con: sqlite3.Connection, day: str) -> int:
    """Queue stored solution posts and posts with escaped emoji once.
    Returns pages queued."""
    from workgraph.agents.study import siteindex_store as store

    if store.get_meta(con, META):
        return 0
    rows = con.execute(
        "SELECT url, depth FROM pages WHERE status='ok' AND url LIKE ? "
        "AND (url LIKE ? OR instr(coalesce(text, ''), '\\u') > 0)",
        (f"%://{HOST}/%", f"%://{HOST}/problems/%/solutions/%"),
    ).fetchall()
    for url, depth in rows:
        store.enqueue(con, url, int(depth or 0), 2.5, REREAD)
    store.set_meta(con, META, day)
    return len(rows)
