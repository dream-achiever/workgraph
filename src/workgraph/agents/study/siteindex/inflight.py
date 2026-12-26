# SPDX-License-Identifier: Apache-2.0
"""The page a crawl is reading now, without holding the index's write lock
(2026-12-26).

The crawl took a page off the queue and then read it from the network inside
the same write transaction, over a whole chain of "not modified" answers. A
slow site held its index's lock for longer than the 30 s another writer
waits: "database is locked" ended three runs of the week of 2026-12-20.
``hold`` commits before the read, so nobody waits on the network, and
remembers the page's queue row; ``restore`` queues it again when a run was
stopped in the middle of the read (the open transaction did that before).
"""

from __future__ import annotations

import sqlite3

from workgraph.agents.study.siteindex import store

META = "inflight"
_COLS = ("url", "depth", "prio", "via", "anchor", "area")


def hold(con: sqlite3.Connection, q: sqlite3.Row) -> None:
    """``q`` is being read: its queue row kept, the write lock let go."""
    store.set_meta(con, META, {c: q[c] for c in _COLS})
    con.commit()


def clear(con: sqlite3.Connection) -> None:
    """The page read last is stored (committed by the caller)."""
    con.execute("DELETE FROM meta WHERE key=?", (META,))


def restore(con: sqlite3.Connection) -> bool:
    """Queue the page a stopped run was reading; True when there was one."""
    q = store.get_meta(con, META)
    if not isinstance(q, dict) or not q.get("url"):
        return False
    store.enqueue(
        con,
        str(q["url"]),
        int(q.get("depth") or 0),
        float(q.get("prio") or 0.0),
        str(q.get("via") or ""),
        str(q.get("anchor") or ""),
        str(q.get("area") or ""),
    )
    clear(con)
    return True
