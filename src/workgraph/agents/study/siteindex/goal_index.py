# SPDX-License-Identifier: Apache-2.0
"""Only pages that fit the current goal stay in the website index
(``goal_only``, 2026-12-16).

A page read by the goal crawl is scored for every goal; one that fits none
of them is ``dormant`` (``siteindex_frontier.save_scores``). With
``goal_only`` on, a dormant page is not indexed: its search text, graph
nodes and outgoing site links (``cites``) are removed, so no search, card,
pack, topic list or site suggestion can reach it. The page row stays with its
text and meaning vector, so it is not read again for nothing and is scored
again when the goal changes.

When a new goal version makes a hidden page fit again (``Frontier.start`` or
the doctor's ``realign`` scores it again), ``sync`` puts it back: its search
text at once, its graph nodes after a re-read queued at the weekly re-read
priority (``siteindex_refresh.VIA``).

Only a page whose own content fits the goal is indexed (``content`` at
least ``RELEVANT``, mandatory note 2026-12-23): a hub page (a list of goal
posts, a tag page) is not dormant, so the crawl still follows its links, but
it is kept out of the index like a dormant page (2,237 such pages answered
searches before: tag pages, comment pages, an MIT course's image pages). A
promotional or paid page scores no content (``siteindex_promo``). You can
bring back any page with ``study site mark URL useful`` (a mark wins over
the scores). With ``goal_only`` off nothing changes.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from workgraph.agents.study.siteindex import refresh, store
from workgraph.agents.study.siteindex.score import RELEVANT

# a read page kept out of the index: it fits no goal (dormant), or only
# lists pages that do (its own content is under RELEVANT)
OUT = f"(dormant=1 OR (content IS NOT NULL AND content < {RELEVANT}))"
# pages search cannot reach: those, and link hubs or outlines read with no
# text of their own (21 pages, scored by title, counted as indexed 2026-12-27).
# For counting only: their graph nodes (a course outline) stay
UNSEARCHED = f"({OUT} OR coalesce(text, '') = '')"


def enabled(paths: Any, cfg: Any = None) -> bool:
    """The study config's ``goal_only`` (off when the config cannot be read)."""
    if cfg is not None:
        return bool(getattr(cfg, "goal_only", False))
    from workgraph.agents.study import config as cfgmod

    try:
        return bool(cfgmod.load(paths).goal_only)
    except (OSError, ValueError):
        return False


def hide(con: sqlite3.Connection, url: str) -> None:
    """One page out of the index: no search text, graph nodes or site links."""
    con.execute("DELETE FROM fts WHERE url=?", (url,))
    store.clear_derived(con, url)
    con.execute("DELETE FROM cites WHERE src=?", (url,))


def settle(con: sqlite3.Connection, url: str) -> bool:
    """Hide ``url`` when it is out of the index (``OUT``); True when it fits
    no goal at all (dormant: the crawl's off-goal count), False for a hub
    page hidden for its links' sake, or a page that stays."""
    r = con.execute(
        f"SELECT dormant FROM pages WHERE url=? AND status='ok' AND {OUT}", (url,)
    ).fetchone()
    if r is None:
        return False
    hide(con, url)
    return bool(r[0])


def _indexed(con: sqlite3.Connection) -> set[str]:
    urls = {r[0] for r in con.execute("SELECT url FROM fts")}
    urls |= {r[0] for r in con.execute("SELECT DISTINCT url FROM nodes") if r[0]}
    urls |= {r[0] for r in con.execute("SELECT DISTINCT src FROM cites")}
    return urls


def sync(con: sqlite3.Connection, url: str = "") -> dict[str, int]:
    """Make the index match the pages' current goal scores: dormant pages
    out, pages that fit again back in. Returns ``{"hidden", "back"}``.
    ``url``: only that page.

    A page out of the goal leaves the index whatever its status: a gone
    page kept its search text (an archived copy may serve it), and 9 gone
    tag and listing pages that fit no goal still answered searches
    (2026-12-23). Only a page read ``ok`` comes back."""
    indexed = _indexed(con)
    hidden = back = 0
    rows = con.execute(
        f"SELECT url, title, headings, text, depth, status, {OUT} AS out FROM pages "
        "WHERE goal_ver IS NOT NULL AND goal_ver != '' AND (?='' OR url=?)",
        (url, url),
    ).fetchall()
    in_fts = {r[0] for r in con.execute("SELECT url FROM fts")}
    for r in rows:
        page = r["url"]
        if r["out"]:
            if page in indexed:
                hide(con, page)
                hidden += 1
        elif r["status"] == "ok" and page not in in_fts and r["text"]:
            _show(con, r)
            back += 1
    return {"hidden": hidden, "back": back}


def _show(con: sqlite3.Connection, r: sqlite3.Row) -> None:
    import json

    try:
        heads = json.loads(r["headings"] or "[]")
    except ValueError:
        heads = []
    con.execute(
        "INSERT INTO fts(url, title, headings, text) VALUES (?, ?, ?, ?)",
        (r["url"], r["title"] or "", " | ".join(map(str, heads)), r["text"]),
    )
    # its graph nodes come back with a re-read (the weekly re-read's lane)
    store.enqueue(con, r["url"], int(r["depth"] or 0), refresh.PRIO, refresh.VIA)


def count(con: sqlite3.Connection) -> int:
    """Pages read but not in the index: they fit no goal now, only list
    pages that do, or have no text to search."""
    return int(
        con.execute(
            f"SELECT COUNT(*) FROM pages WHERE status='ok' AND {UNSEARCHED}"
        ).fetchone()[0]
    )
