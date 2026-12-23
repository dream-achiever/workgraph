# SPDX-License-Identifier: Apache-2.0
"""Every URL a website index has seen, fetched or not (ADR-0077 §39).

List widely, fetch narrowly: a sitemap, a menu, a course's table of contents
or a feed names hundreds of URLs at the cost of one page. Each URL is kept in
``inventory`` with its link text (a sitemap URL's slug stands in), its URL
section (``area``), where it was found and its estimated relevance (``est``,
the best of ``siteindex_score.link``'s content and hub scores). Only URLs at
or above ``QUEUE_MIN`` go to the crawl queue; the rest stay listed, so a new
goal can pick them up later without reading the site again, and coverage can
say how many relevant URLs are still unread.
"""

from __future__ import annotations

import re
import sqlite3
import urllib.parse
from typing import Any

from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_terms as terms
from workgraph.agents.study.siteindex_goal import Goal

_DATE_SEG = re.compile(r"^(?:19|20)\d\d$|^[0-3]?\d$")


def area_of(url: str) -> str:
    """The URL's section: two path levels when the page sits deeper; date
    folders (``/2017/09/03/``) are not sections and are skipped."""
    segs = [
        s
        for s in urllib.parse.urlsplit(url).path.split("/")
        if s and not _DATE_SEG.match(s)
    ]
    if len(segs) >= 3:
        return f"/{segs[0]}/{segs[1]}/"
    return f"/{segs[0]}/" if len(segs) == 2 else "/"


def add(
    con: sqlite3.Connection,
    goals: list[Goal],
    url: str,
    anchor: str = "",
    source: str = "link",
    depth: int = 0,
    parent: float = 0.0,
    child: bool = False,
    nxt: bool = False,
) -> score.Score:
    """List ``url`` (or improve its entry); its estimate now."""
    text = anchor or terms.slug_words(url)
    old = con.execute(
        "SELECT anchor, parent, child, nxt, depth FROM inventory WHERE url=?", (url,)
    ).fetchone()
    if old is not None:  # keep the best evidence seen for this URL
        if not anchor and old[0]:
            text = old[0]
        parent, child, nxt = (
            max(parent, old[1]),
            child or bool(old[2]),
            nxt or bool(old[3]),
        )
        depth = min(depth, old[4])
    s = score.link(goals, url, text, parent, child, nxt)
    area = area_of(url)
    if old is None:
        con.execute(
            "INSERT INTO sections(area, listed) VALUES (?, 1) "
            "ON CONFLICT(area) DO UPDATE SET listed=listed+1",
            (area,),
        )
    con.execute(
        "INSERT OR REPLACE INTO inventory(url, anchor, area, source, est, parent, "
        "child, nxt, depth) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (url, text[:200], area, source, s.best, parent, int(child), int(nxt), depth),
    )
    return s


def from_feed(data: bytes) -> list[tuple[str, str]]:
    """(url, title) of a site's RSS/Atom feed items."""
    from workgraph import report
    from workgraph.agents.study import feeds

    try:
        items = feeds.parse_feed(data, "site", "intermediate")
    except (ValueError, SyntaxError):  # a) not a feed (XML ParseError is a SyntaxError)
        return []
    except Exception:  # c) anything else: no items, recorded
        report.exception("study-sites", "parse a site feed")
        return []
    return [(it.url, it.title) for it in items if it.url]


def rescore(con: sqlite3.Connection, goals: list[Goal]) -> int:
    """Estimate every listed URL again (after a goal changed); count."""
    rows = con.execute(
        "SELECT url, anchor, parent, child, nxt FROM inventory"
    ).fetchall()
    for r in rows:
        s = score.link(goals, r[0], r[1], r[2], bool(r[3]), bool(r[4]))
        con.execute(
            "UPDATE inventory SET est=?, area=? WHERE url=?",
            (s.best, area_of(r[0]), r[0]),
        )
    return len(rows)


def unread(
    con: sqlite3.Connection, minimum: float = score.QUEUE_MIN, limit: int = 0
) -> list[dict[str, Any]]:
    """Listed URLs at or above ``minimum`` with no kept page yet, outside
    sections that stopped giving goal pages (saturated)."""
    sql = (
        "SELECT i.url, i.anchor, i.area, i.est, i.depth FROM inventory i "
        "LEFT JOIN pages p ON p.url=i.url "
        "LEFT JOIN sections s ON s.area=i.area "
        "WHERE i.est>=? AND p.url IS NULL AND COALESCE(s.saturated, 0)=0 "
        "ORDER BY i.est DESC"
    )
    args: tuple[Any, ...] = (minimum, limit) if limit else (minimum,)
    rows = con.execute(sql + (" LIMIT ?" if limit else ""), args).fetchall()
    return [
        dict(zip(("url", "anchor", "area", "est", "depth"), r, strict=True))
        for r in rows
    ]


def waiting(con: sqlite3.Connection, minimum: float) -> int:
    """Listed addresses at or above ``minimum`` (estimated from the address
    and link text), not read and not in the queue yet: the queue holds a
    site's best ``siteindex_frontier.QUEUE_CAP`` and refills from here."""
    queued = {r[0] for r in con.execute("SELECT url FROM queue")}
    return sum(r["url"] not in queued for r in unread(con, minimum))
