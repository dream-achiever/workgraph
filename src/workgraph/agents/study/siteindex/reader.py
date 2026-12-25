# SPDX-License-Identifier: Apache-2.0
"""Read goal pages again when workgraph reads pages differently.

The index keeps a page's text, not its HTML. So a release that changes how
a page becomes text (ads and marketing left out, a new site reader, a better
PDF or title rule) reached only pages read after it: the weekly refresh
(``siteindex_refresh``) puts back 40 pages per site a week, and 17,405 goal
pages were kept with the old rules (2026-12-17, after ``siteindex_ads``).

``READER`` is a fingerprint of the code that turns a fetched page into the
stored text (``MODULES``): their syntax trees without docstrings, so a
comment or docstring edit changes nothing. When it differs from the one a
site's index last saw (meta ``META``), every goal page read before that
moment is out of date. The daily goal page audit (``siteindex_pageaudit``)
calls ``queue`` per site: up to ``per_day`` of them, best goal pages first,
are queued to read again in full (ETag cleared, so never a 304), with the
refresh tag, so a failed re-read keeps the stored copy
(``siteindex_refresh.keeps_copy``). Thin pages go first; the others after the
site's unread goal pages (``siteindex_refresh.LATER``). A page is tried
``MAX_TRIES`` times per reader. A site first seen by this module counts as
read by an older reader: pages kept before it existed were never read with
today's rules.
"""

from __future__ import annotations

import ast
import datetime as dt
import functools
import hashlib
import importlib.util
import sqlite3
from typing import Any

from workgraph.agents.study.siteindex import store
from workgraph.agents.study.siteindex.refresh import LATER, THIN, VIA

META = "reader"  # {"ver", "since", "tried": {url: n}, "queued", "day"}
PRIO = 1.9  # thin pages, the ones a reader fix repairs: before new links
PER_DAY = 20  # goal pages per site per day (config site_reread_per_day)
# every stale goal page at once (config site_goal_limits off, the default)
ALL = 1_000_000_000
MAX_TRIES = 2  # re-reads of one page for one reader version
RELEVANT = 0.5  # goal page: same bar as siteindex_pageaudit.goal_pages
THIN_PER_HOUR = 10  # thin goal pages per site per hour (siteindex_repair)
# the code that turns a fetched page into the stored text
MODULES = (  # the moved files: an old path's spec is its alias (ADR-0110)
    "workgraph.agents.study.notes.kb",
    "workgraph.agents.study.learnsites.sites",
    "workgraph.agents.study.core.ads",
    "workgraph.agents.study.siteindex.extract",
    "workgraph.agents.study.siteindex.title",
    "workgraph.agents.study.siteindex.pdf",
    "workgraph.agents.study.browser.bookmarks_readers",
)


# The reader as moved into sub-packages (ADR-0110) is the reader before the
# move: only its import lines changed. A new fingerprint would re-read every
# goal page (~17.5k), so the moved code keeps the old one. Any later edit to a
# MODULES file gives a new fingerprint and starts a re-read as before.
SAME_READER = {
    "b7582e54c1b5": "aa39caad7197",
    # extract.links skips a link urllib refuses (2026-12-25): such a page
    # failed whole before, so no stored page's text changes; no re-read
    "c3a0733a98c3": "aa39caad7197",
}


def _strip_docs(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (
            isinstance(body, list)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            body.pop(0)
    return tree


def fingerprint(sources: list[str]) -> str:
    """12 hex characters for these module sources (docstrings and comments
    do not count)."""
    h = hashlib.sha256()
    for src in sources:
        tree = _strip_docs(ast.parse(src))
        h.update(ast.dump(tree, include_attributes=False).encode())
    return h.hexdigest()[:12]


@functools.cache
def version() -> str:
    """The installed reader's fingerprint ("" when a module cannot be read:
    then nothing is queued)."""
    sources = []
    for name in MODULES:
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin is None:
            return ""
        try:
            with open(spec.origin, encoding="utf-8") as f:
                sources.append(f.read())
        except OSError:
            return ""
    fp = fingerprint(sources)
    return SAME_READER.get(fp, fp)


def _state(con: sqlite3.Connection, ver: str, day: str) -> dict[str, Any]:
    """This site's reader state; a new reader starts a new round on ``day``
    (pages keep only the day they were read)."""
    have = store.get_meta(con, META) or {}
    if not isinstance(have, dict) or have.get("ver") != ver:
        return {"ver": ver, "since": day, "tried": {}, "queued": 0, "day": ""}
    have.setdefault("tried", {})
    return have


def stale(con: sqlite3.Connection, since: str) -> list[tuple[str, int]]:
    """(url, depth) of goal pages last read before the day ``since``: thin
    ones (under ``THIN`` characters, the pages a reader fix repairs) first,
    then best first."""
    return [
        (r[0], int(r[1] or 0))
        for r in con.execute(
            """
            SELECT p.url, p.depth FROM pages p
            WHERE p.status = 'ok' AND coalesce(p.archived, 0) = 0
              AND coalesce(p.xcanon, '') = ''
              AND coalesce(p.fetched, '') != '' AND p.fetched < ?
              AND EXISTS (SELECT 1 FROM page_goal g
                          WHERE g.url = p.url AND g.content >= ?)
            ORDER BY length(coalesce(p.text, '')) < ? DESC,
                     (SELECT max(g.content) FROM page_goal g WHERE g.url = p.url)
                     DESC, p.fetched
            """,
            (since, RELEVANT, THIN),
        )
    ]


def thin_stale(con: sqlite3.Connection, ver: str, day: str) -> list[tuple[str, int]]:
    """(url, depth) of pages read as almost nothing (under ``THIN``
    characters) or failed as ``short`` by an older reader, with tries left.
    Any goal score: a page a reader bug cut to its headline was scored on that
    headline (antirez.com posts scored 0.0), so only a re-read can show it
    fits; a short failure may be a page the new reader reads (a forward, a
    later <article>). Guessed paths are left to ``siteindex_guess``, a
    bookmark keeps its own back-off (ADR-0103)."""
    st = _state(con, ver, day)
    tried: dict[str, int] = st["tried"]
    rows = con.execute(
        """
        SELECT p.url, p.depth FROM pages p
        WHERE ((p.status = 'ok' AND length(coalesce(p.text, '')) < ?)
               OR (p.status = 'short' AND coalesce(p.bookmarked, 0) = 0))
          AND coalesce(p.archived, 0) = 0
          AND coalesce(p.xcanon, '') = '' AND coalesce(p.via, '') != 'well-known'
          AND coalesce(p.fetched, '') != '' AND p.fetched < ?
        ORDER BY coalesce((SELECT max(g.content) FROM page_goal g
                           WHERE g.url = p.url), 0) DESC, p.fetched
        """,
        (THIN, st["since"]),
    ).fetchall()
    return [(r[0], int(r[1] or 0)) for r in rows if int(tried.get(r[0], 0)) < MAX_TRIES]


def queue_thin(
    con: sqlite3.Connection,
    today: dt.date,
    limit: int = THIN_PER_HOUR,
    ver: str | None = None,
) -> list[str]:
    """Hourly share (``siteindex_repair``) of the thin goal pages an older
    reader read, on top of ``queue``'s daily share; same tries per page.
    Returns the URLs queued."""
    ver = version() if ver is None else ver
    if limit <= 0 or not ver:
        return []
    day = today.isoformat()
    st = _state(con, ver, day)
    tried: dict[str, int] = st["tried"]
    queued_now = {r[0] for r in con.execute("SELECT url FROM queue")}
    got: list[str] = []
    for url, depth in thin_stale(con, ver, day):
        if len(got) >= limit:
            break
        if url in queued_now:
            continue
        con.execute("UPDATE pages SET etag='', modified='' WHERE url=?", (url,))
        store.enqueue(con, url, depth, PRIO, VIA)
        tried[url] = int(tried.get(url, 0)) + 1
        got.append(url)
    if got:
        st["tried"] = tried
        st["queued"] = int(st.get("queued", 0)) + len(got)
        store.set_meta(con, META, st)
    return got


def queue(
    con: sqlite3.Connection,
    today: dt.date,
    per_day: int = PER_DAY,
    ver: str | None = None,
) -> dict[str, int]:
    """Queue today's share of this site's goal pages read by an older reader.
    Returns {"queued", "left"}; once a day per site, nothing when
    ``per_day`` is 0."""
    ver = version() if ver is None else ver
    if per_day <= 0 or not ver:
        return {"queued": 0, "left": 0}
    day = today.isoformat()
    st = _state(con, ver, day)
    tried: dict[str, int] = st["tried"]
    queued_now = {r[0] for r in con.execute("SELECT url FROM queue")}
    todo = [
        (u, d) for u, d in stale(con, st["since"]) if int(tried.get(u, 0)) < MAX_TRIES
    ]
    if st.get("day") == day:  # once a day: report what still waits
        return {"queued": 0, "left": sum(u not in queued_now for u, _ in todo)}
    thin = {
        r[0]
        for r in con.execute(
            "SELECT url FROM pages WHERE length(coalesce(text, '')) < ?", (THIN,)
        )
    }
    got = 0
    for url, depth in todo:
        if got >= per_day:
            break
        if url in queued_now:  # read again by the next crawl already: in full
            con.execute("UPDATE pages SET etag='', modified='' WHERE url=?", (url,))
            continue
        con.execute("UPDATE pages SET etag='', modified='' WHERE url=?", (url,))
        store.enqueue(con, url, depth, PRIO if url in thin else LATER, VIA)
        queued_now.add(url)
        tried[url] = int(tried.get(url, 0)) + 1
        got += 1
    # pages read since (or given up) leave the list
    live = {u for u, _ in todo} | {u for u, n in tried.items() if n >= MAX_TRIES}
    st["tried"] = {u: n for u, n in tried.items() if u in live}
    st["queued"] = int(st.get("queued", 0)) + got
    st["day"] = day
    store.set_meta(con, META, st)
    return {"queued": got, "left": sum(u not in queued_now for u, _ in todo)}
