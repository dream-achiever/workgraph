# SPDX-License-Identifier: Apache-2.0
"""Pages that moved without a redirect (ADR-0077 §39).

Some sites move their articles to a new section and leave the old address
answering an error instead of a redirect: systemdesignschool.io moved
``/distributed-systems/consensus-algorithms`` to ``/domain-knowledge/...``
and ``/fundamentals/...`` while the old path answered HTTP 500 for good, so
the page stayed ``network`` and was retried for 38 days for nothing (23 such
pages on 2026-12-13).

``settle`` finds each failed page (``FAILED``: an HTTP error or offline,
never a bot block or a sign-in) whose article name, the last part of its
path, is also the name of another address of the same site:

- that address is already read (``ok``, or a ``duplicate`` of a read page):
  the content is indexed, the failed address is retired as ``gone``;
- that address is only known (a link, the sitemap, the queue): it is queued
  at the failed page's priority, and the failed address retired.

Guards against a false twin: the name must look like an article
(``MIN_SLUG`` characters, not a generic name like ``introduction``), and a
name found in more than ``MAX_PLACES`` sections of the site is ambiguous
(``/java/basics`` vs ``/python/basics``) and left alone. Bookmarked pages are
never retired. Every move is kept in the site's meta ``moved`` (old -> new).
"""

from __future__ import annotations

import sqlite3
import urllib.parse
from collections import defaultdict

from workgraph.agents.study import siteindex_store as store

FAILED = ("network", "gone", "gaveup")  # HTTP errors and offline, not blocks
READ = ("ok", "duplicate")
MIN_SLUG = 8
MAX_PLACES = 3  # a name in more sections than this is too common to match
GENERIC = frozenset(
    {
        "index", "introduction", "overview", "summary", "conclusion", "about",
        "getting-started", "readme", "contents", "faq", "basics", "examples",
        "exercises", "solutions", "solution", "practice", "resources",
    }
)  # fmt: skip
META = "moved"
PRIO = 2.0


def slug(url: str) -> str:
    """The article name of ``url`` ("" when it has none worth matching)."""
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    name = path.rsplit("/", 1)[-1].lower()
    if "/" not in path.strip("/") or len(name) < MIN_SLUG or name in GENERIC:
        return ""  # a top-level page or a generic name
    return name.removesuffix(".html")


def _known(con: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """Article name -> {url: how it is known} over pages, inventory, queue."""
    out: dict[str, dict[str, str]] = defaultdict(dict)
    for url, status in con.execute("SELECT url, status FROM pages"):
        if s := slug(url):
            out[s][url] = str(status or "")
    for table in ("inventory", "queue"):
        for (url,) in con.execute(f"SELECT url FROM {table}"):  # noqa: S608
            if (s := slug(url)) and url not in out[s]:
                out[s][url] = table
    return out


def _twin(url: str, places: dict[str, str]) -> tuple[str, str]:
    """(new address, how it is known) for failed ``url``; ("", "") if none."""
    others = {u: how for u, how in places.items() if u != url and how not in FAILED}
    if not others or len(places) > MAX_PLACES:
        return "", ""
    for want in (READ, ("queue",), ("inventory",)):
        hit = sorted(u for u, how in others.items() if how in want)
        if hit:
            return hit[0], others[hit[0]]
    return "", ""


def settle(con: sqlite3.Connection, day: str) -> list[dict[str, str]]:
    """Retire failed pages whose article lives at another address of the
    site; queue that address when it was not read yet. Returns the moves."""
    known = _known(con)
    marks = ",".join("?" * len(FAILED))
    rows = con.execute(
        f"SELECT url, depth FROM pages WHERE status IN ({marks}) AND bookmarked=0",  # noqa: S608
        FAILED,
    ).fetchall()
    moved = dict(store.get_meta(con, META) or {})
    out: list[dict[str, str]] = []
    for url, depth in rows:
        if url in moved:  # settled on an earlier day
            continue
        s = slug(url)
        new, how = _twin(url, known.get(s, {})) if s else ("", "")
        if not new:
            continue
        if how not in READ:
            store.enqueue(con, new, int(depth or 1), PRIO, "moved")
        con.execute("DELETE FROM queue WHERE url=?", (url,))
        store.mark(con, url, "gone", day)
        moved[url] = new
        out.append({"url": url, "to": new, "read": "yes" if how in READ else "queued"})
    if out:
        store.set_meta(con, META, moved)
    return out
