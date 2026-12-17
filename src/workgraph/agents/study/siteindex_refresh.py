# SPDX-License-Identifier: Apache-2.0
"""Read indexed pages again once a week, so the index follows the site.

Before (2026-12-13) a page left the queue once read and nothing ever put it
back: 20,653 indexed pages, 0 in a queue, ~8,000 read more than a week ago.
The revisit interval (``siteindex_frontier.Frontier.fresh``) only decided
whether a page that came back through the queue was read; none came back.
So an edited article, a listing with new posts or a renamed page stayed as
first read.

Once a week per site (``EVERY`` days, the first week day picked from the
host name so sites spread over the week) ``queue`` puts back up to
``PER_SITE`` pages read at least ``EVERY`` days ago, in this order:

1. start pages: bookmarked pages, the home page (depth 0) and listings
   (``/tag/``, ``/category/``, ``/archive``): new posts appear there;
2. goal pages: pages that score ``RELEVANT`` or more for a goal, best first,
   oldest read first. Off-goal pages are never refreshed (they only cost
   page budget), and Internet Archive copies are left as they are.

The crawl reads a ``VIA`` row even when the page counts as fresh, and the
goal crawl asks with the page's ETag first (a 304 costs no download). A
re-read that fails (block, sign-in wall, empty page, gone) keeps the good
copy: ``keeps_copy``. A changed page is stored, scored and its new links are
listed, as on a first read.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
import zlib

from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store

VIA = "refresh"
EVERY = 7  # days between two refreshes of one site
PER_SITE = 40  # pages queued again per site per week
PRIO = 2.0  # after bookmarks (3.0) and home (2.5), before new links (0.3-0.95)
META = "refresh"  # {"last": day}

_LISTING = re.compile(
    r"/(?:tags?|tagged|topics?|category|categories|archive|blog|posts?)/?$"
    r"|/(?:tags?|tagged|category|categories|archive|page)/"
)


def due(con: sqlite3.Connection, host: str, today: dt.date) -> bool:
    """A week since this site's last refresh; a site never refreshed waits
    for its own week day, so the first week does not refresh every site at
    once."""
    last = str((store.get_meta(con, META, {}) or {}).get("last") or "")
    if not last:
        return zlib.crc32(host.encode()) % EVERY == today.toordinal() % EVERY
    try:
        return (today - dt.date.fromisoformat(last)).days >= EVERY
    except ValueError:
        return True


def is_start(url: str, depth: int, bookmarked: int) -> bool:
    path = url.split("?")[0].split("#")[0]
    return bool(bookmarked) or depth == 0 or bool(_LISTING.search(path))


def pick(
    con: sqlite3.Connection, today: dt.date, limit: int | None = PER_SITE
) -> list[tuple[str, int]]:
    """(url, depth) of the pages to read again, start pages first;
    ``limit`` None: the first ``PER_SITE`` start pages and every goal page."""
    since = (today - dt.timedelta(days=EVERY)).isoformat()
    rows = con.execute(
        "SELECT url, depth, bookmarked, content, fetched FROM pages "
        "WHERE status='ok' AND archived=0 AND fetched != '' AND fetched <= ? "
        "AND COALESCE(xcanon,'')='' AND url NOT IN (SELECT url FROM queue)",
        (since + "~",),
    ).fetchall()
    scored = any((r[3] or 0) > 0 for r in rows)
    start, goal = [], []
    for url, depth, booked, content, fetched in rows:
        if is_start(url, int(depth or 0), int(booked or 0)):
            start.append((str(fetched), url, int(depth or 0)))
        elif not scored or (content or 0) >= score.RELEVANT:
            goal.append((-(content or 0), str(fetched), url, int(depth or 0)))
    start.sort()
    goal.sort()
    if limit is None:  # no count limit on goal pages
        return [(u, d) for _, u, d in start[:PER_SITE]] + [
            (u, d) for _, _, u, d in goal
        ]
    out = [(u, d) for _, u, d in start] + [(u, d) for _, _, u, d in goal]
    return out[:limit]


def queue(
    con: sqlite3.Connection, host: str, today: dt.date, goal_unlimited: bool = False
) -> int:
    """Queue this week's pages to read again; returns how many.
    ``goal_unlimited``: every goal page read a week or more ago, not
    ``PER_SITE`` pages in all."""
    if not due(con, host, today):
        return 0
    got = pick(con, today, None if goal_unlimited else PER_SITE)
    for url, depth in got:
        store.enqueue(con, url, depth, PRIO, VIA)
    store.set_meta(con, META, {"last": today.isoformat(), "queued": len(got)})
    return len(got)


def keeps_copy(q: sqlite3.Row | dict[str, object], old: sqlite3.Row | None) -> bool:
    """A failed or empty re-read of a good page: keep the page as it was.
    A stored error page ("404 Page Not Found" as the title) is no good copy:
    the site's refusal replaces it (``siteindex_pageaudit``, 2026-12-13)."""
    if q["via"] != VIA or old is None or old["status"] != "ok":
        return False
    from workgraph.agents.study.siteindex_pageaudit import error_page

    try:
        title = str(old["title"] or "")
    except (IndexError, KeyError):
        title = ""
    try:  # Chrome's net-error page stored from a render is no good copy either
        text = str(old["text"] or "")
    except (IndexError, KeyError):
        text = ""
    return not error_page(title, text)
