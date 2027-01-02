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

import datetime as dt
import re
import sqlite3
import urllib.parse
from collections.abc import Container
from typing import Any

VIA = "well-known"
MIN_CHARS = 400  # the unread audit's "almost nothing" (``siteindex_unread``)
MIN_LINKS = 3
# addresses that hold no article of their own: a tag's post list, a source or
# data file an article links to (svix.com /blog/tags/aws, vorpus.org *.py,
# cert-manager.io *.yaml; each "short" and retried for weeks, 2027-01-02)
_NO_ARTICLE = re.compile(
    r"/(?:tags?|tagged|category|categories)/[^/]+/?$"
    r"|\.(?:ya?ml|xml|rss|toml|ini|cfg|csv|json|sh|py|c|h|cc|cpp|go|rs|java|js|ts)$",
    re.I,
)


def no_article(url: str) -> bool:
    """``url`` read as nothing because nothing is there to read: its short
    answer is an outcome, not a failure to retry."""
    return bool(_NO_ARTICLE.search(urllib.parse.urlsplit(url).path))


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
    if via == VIA or (row is not None and (row[0] or "") == VIA):
        return True
    return only_guessed(con, url)


def only_guessed(con: sqlite3.Connection, url: str) -> bool:
    """A well-known path at the site's root that no stored page links to. A
    failed page keeps no ``via`` and its retry comes as ``retry``: such
    guesses stayed "short" failures for ever (praxistao.com 23, etumaw.com 7,
    agi.safe.ai 8; 2026-12-23)."""
    from workgraph.agents.study.siteindex.seed import WELL_KNOWN

    parts = urllib.parse.urlsplit(url)
    if parts.query or parts.path.rstrip("/") not in WELL_KNOWN:
        return False
    linked = con.execute(
        "SELECT 1 FROM edges WHERE dst=? LIMIT 1", ("p:" + url,)
    ).fetchone()
    return linked is None


def nothing(
    con: sqlite3.Connection, url: str, via: str, bookmarked: Container[str]
) -> bool:
    """A short answer from ``url`` means no page is there (never a bookmark)."""
    return url not in bookmarked and (guessed(con, url, via) or no_article(url))


def settle_one(
    con: sqlite3.Connection, url: str, today: dt.date, got: dict[str, Any]
) -> None:
    """``empty``, not a failure, in the run that read it: a blocked guess
    counted as one until the site's next run (medium.engineering/problems,
    2027-01-02)."""
    from workgraph.agents.study.siteindex import store

    store.mark(con, url, "empty", today.isoformat(), "empty")
    got["skipped"] += 1


def failed(con: sqlite3.Connection) -> list[str]:
    """Addresses kept as failures with no page behind them: a guess that was
    answered with nothing (``short``) or a bot check (``blocked``: agent.md, a
    site no run reads any more, kept its guesses for ever), and a tag list or
    source file with nothing to read."""
    rows = con.execute(
        "SELECT url, status FROM pages WHERE status IN ('short', 'blocked') "
        "AND COALESCE(bookmarked, 0)=0"
    ).fetchall()
    return [
        u
        for u, status in rows
        if only_guessed(con, u) or (status == "short" and no_article(u))
    ]


def settle_failed(con: sqlite3.Connection, day: str) -> list[str]:
    """``failed`` ones become ``empty`` (no page there) and leave the queue."""
    from workgraph.agents.study.siteindex import store

    urls = failed(con)
    for u in urls:
        store.mark(con, u, "empty", day, "guess_failed")
        store.done(con, u)
    return urls


def settle(con: sqlite3.Connection, fetched: str) -> list[str]:
    """Stored guessed pages that are shells: marked ``empty`` and taken out of
    search and the graph. Returns their URLs (the hourly repair reports them)."""
    from workgraph.agents.study.siteindex import goal_index as gidx
    from workgraph.agents.study.siteindex import store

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
        store.mark(con, url, "empty", fetched, "guess_shell")
        gidx.hide(con, url)
        done.append(url)
    return done
