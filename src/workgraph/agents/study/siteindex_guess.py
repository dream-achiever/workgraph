# SPDX-License-Identifier: Apache-2.0
"""Guessed addresses that answer with the site's empty shell (ADR-0077 §39).

The crawl tries well-known paths on every site (``siteindex_crawl.WELL_KNOWN``:
``/course``, ``/learn``, ``/practice`` ...). A site without such a page often
answers 200 with its app shell or a bare template instead of a 404
(engineering.zalando.com: four 104-character copies, each reported by the
doctor as "a page that matters read as almost nothing"). Such an answer is not
a page: it is stored ``empty`` (an outcome, not a failure; never retried) and
kept out of search. A guessed path that holds real text or links stays a page,
and a bookmarked address is never treated as a guess.
"""

from __future__ import annotations

import sqlite3
from typing import Any

VIA = "well-known"
MIN_CHARS = 400  # the unread audit's "almost nothing" (``siteindex_unread``)
MIN_LINKS = 3


def shell(ex: Any) -> bool:
    """A read that holds no page: under ``MIN_CHARS`` of text, under
    ``MIN_LINKS`` links and no outline."""
    text = (getattr(ex, "text", "") or "").strip()
    return (
        len(text) < MIN_CHARS
        and len(getattr(ex, "links", None) or []) < MIN_LINKS
        and not getattr(ex, "outline", None)
    )


def guessed(con: sqlite3.Connection, url: str, via: str) -> bool:
    """``url`` was only guessed: queued as a well-known path, or re-read
    (refresh) after being stored from one; never a bookmark."""
    row = con.execute(
        "SELECT via, bookmarked FROM pages WHERE url=?", (url,)
    ).fetchone()
    if row is not None and row[1]:
        return False
    return via == VIA or (row is not None and (row[0] or "") == VIA)


def settle(con: sqlite3.Connection, fetched: str) -> list[str]:
    """Stored guessed pages that are shells: marked ``empty`` and taken out of
    search and the graph. Returns their URLs (the hourly repair reports them)."""
    from workgraph.agents.study import siteindex_goal_index as gidx
    from workgraph.agents.study import siteindex_store as store

    rows = con.execute(
        "SELECT url, text FROM pages WHERE status='ok' AND via=? "
        "AND COALESCE(bookmarked, 0)=0 AND LENGTH(COALESCE(text, '')) < ?",
        (VIA, MIN_CHARS),
    ).fetchall()
    done = []
    for url, _ in rows:
        # links counted as the unread audit counts them (graph edges)
        links = con.execute(
            "SELECT COUNT(*) FROM edges WHERE src=?", ("p:" + url,)
        ).fetchone()[0]
        if links >= MIN_LINKS:
            continue
        store.mark(con, url, "empty", fetched)
        gidx.hide(con, url)
        done.append(url)
    return done
