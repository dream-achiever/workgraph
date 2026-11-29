# SPDX-License-Identifier: Apache-2.0
"""The goal crawl's steps around one page (ADR-0077 §39).

``siteindex_crawl.crawl`` calls these only when it crawls for goals
(``siteindex_frontier.Frontier``): a conditional GET for a public page read
before, keeping a repeated page once, and after a page is stored: its text
fingerprint, revisit interval, goal scores, links and the site's feed.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from workgraph.agents.study import siteindex_dedup as dedup
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.feeds import Fetch
from workgraph.agents.study.siteindex_extract import Extract, extract
from workgraph.agents.study.siteindex_frontier import Frontier
from workgraph.agents.study.siteindex_http import Conditional

Log = Callable[[str], None]


def read_cond(con: Any, url: str, cond: Conditional) -> tuple[Extract | None, str, str]:
    """A public page asked for only if it changed: (extract or None when not
    modified, etag, last-modified)."""
    old = store.page(con, url)
    tag = (old["etag"] if old is not None else "") or ""
    mod = (old["modified"] if old is not None else "") or ""
    if old is None or old["status"] != "ok":
        tag = mod = ""
    got = cond(url, tag, mod)
    if got.body is None:
        return None, got.etag, got.modified
    return (
        extract(url, got.body.decode("utf-8", errors="replace")),
        got.etag,
        got.modified,
    )


def duplicate(con: Any, fr: Frontier, q: Any, ex: Extract, today: dt.date) -> bool:
    """Mark a page that repeats another (canonical or same text); True if so."""
    url = q["url"]
    if ex.canonical and fr.in_scope(ex.canonical):
        store.mark(con, url, "duplicate", today.isoformat())
        store.update_page(con, url, canon=ex.canonical)
        if store.page(con, ex.canonical) is None:
            store.enqueue(con, ex.canonical, q["depth"], q["prio"], q["via"])
        fr.got["duplicate"] += 1
        return True
    tw = dedup.twin(con, url, dedup.simhash(ex.text))
    if tw:
        store.mark(con, url, "duplicate", today.isoformat())
        store.update_page(con, url, canon=tw)
        fr.got["duplicate"] += 1
        return True
    return False


def after_read(
    con: Any,
    fr: Frontier,
    q: Any,
    ex: Extract,
    prev: Any,
    etag: str,
    modified: str,
    get: Fetch,
    log: Log,
) -> None:
    """After a page is stored in a goal crawl: fingerprint, revisit interval,
    scores, links and (once per site) its feed."""
    h = dedup.simhash(ex.text)
    store.update_page(con, ex.url, hash=h, etag=etag, modified=modified)
    b = fr.read(con, q, ex)
    if prev is not None and prev["status"] == "ok":
        fr.revisit(con, ex.url, (prev["hash"] or "") != h, b.content >= score.RELEVANT)
    if ex.feed and not store.get_meta(con, "feed_read"):
        store.set_meta(con, "feed_read", ex.feed)
        try:
            n = fr.feed(con, get(ex.feed), q["depth"] + 1)
            log(f"site feed {ex.feed}: {n} posts queued for the goal")
        except Exception as exc:
            log(f"site feed {ex.feed}: not read ({type(exc).__name__})")
