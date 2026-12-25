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

from workgraph import clock, report
from workgraph.agents.study.feeds import Fetch
from workgraph.agents.study.siteindex import dedup, score, store
from workgraph.agents.study.siteindex.extract import Extract, extract
from workgraph.agents.study.siteindex.frontier import Frontier
from workgraph.agents.study.siteindex.http import Conditional

Log = Callable[[str], None]


def read_cond(con: Any, url: str, cond: Conditional) -> tuple[Extract | None, str, str]:
    """A public page asked for only if it changed: (extract or None when not
    modified, etag, last-modified)."""
    old = store.page(con, url)
    tag = (old["etag"] if old is not None else "") or ""
    mod = (old["modified"] if old is not None else "") or ""
    from workgraph.agents.study.siteindex import pdf

    if old is None or old["status"] != "ok" or pdf.stored_raw(old["text"]):
        tag = mod = ""  # a copy stored as a PDF's raw bytes: the file again
    got = cond(url, tag, mod)
    if got.body is None:
        return None, got.etag, got.modified
    if pdf.is_pdf(got.body):  # a paper: its text, never the file's raw bytes
        return pdf.read(url, got.body), got.etag, got.modified
    from workgraph.agents.study.siteindex.crawl import forwarded
    from workgraph.agents.study.siteindex.render import refuse_block
    from workgraph.agents.study.siteindex.seed import chart

    raw = got.body.decode("utf-8", errors="replace")
    ex = extract(url, raw)
    refuse_block(url, ex.title)  # a block page is not the page
    forwarded(url, raw, ex)  # a page that only forwards: moved, not short
    chart(raw, ex)  # a lone chart: nothing to read, not a failure
    return ex, got.etag, got.modified


def duplicate(con: Any, fr: Frontier, q: Any, ex: Extract, today: dt.date) -> bool:
    """Mark a page that repeats another (canonical or same text); True if so."""
    url = q["url"]
    if ex.canonical and fr.in_scope(ex.canonical):
        store.mark(con, url, "duplicate", today.isoformat(), "duplicate")
        store.update_page(con, url, canon=ex.canonical)
        if store.page(con, ex.canonical) is None:
            store.enqueue(con, ex.canonical, q["depth"], q["prio"], q["via"])
        fr.got["duplicate"] += 1
        return True
    tw = dedup.twin(con, url, dedup.simhash(ex.text), ex.title)
    if tw:
        store.mark(con, url, "duplicate", today.isoformat(), "duplicate")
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
    scores, citations, links and (first time) its feed."""
    h = dedup.simhash(ex.text)
    page = ex.as_page()
    store.update_page(
        con,
        ex.url,
        hash=h,
        etag=etag,
        modified=modified,
        quality=float(page.get("quality", -1)),
        published=str(page.get("published") or ""),
    )
    b = fr.read(con, q, ex)
    con.execute("DELETE FROM cites WHERE src=?", (ex.url,))
    if b.content >= score.RELEVANT:  # what a relevant page cites: new sources
        from workgraph.agents.study.siteindex.extract import host_of

        con.executemany(
            "INSERT OR IGNORE INTO cites(src, url, host, anchor) VALUES (?, ?, ?, ?)",
            [(ex.url, u, host_of(u), a) for u, a in ex.cites],
        )
    if prev is not None and prev["status"] == "ok":
        fr.revisit(con, ex.url, (prev["hash"] or "") != h, b.content >= score.RELEVANT)
    if ex.feed and not store.get_meta(con, "feed_read"):
        store.set_meta(con, "feed_read", ex.feed)
        poll_feed(con, fr, get, clock.today(), log, q["depth"] + 1)


FEED_EVERY = 7  # days between two reads of a site's feed


def poll_feed(
    con: Any, fr: Frontier, get: Fetch, today: dt.date, log: Log, depth: int = 1
) -> int:
    """Read the site's feed when it was not read in ``FEED_EVERY`` days, so
    new posts are listed even when no page linking it is read again."""
    url = store.get_meta(con, "feed_read")
    last = str(store.get_meta(con, "feed_day") or "")
    if not url:
        return 0
    try:
        if last and (today - dt.date.fromisoformat(last)).days < FEED_EVERY:
            return 0
    except ValueError:
        pass
    store.set_meta(con, "feed_day", today.isoformat())
    try:
        n = fr.feed(con, get(url), depth)
    except Exception as exc:
        report.exception("study-sites", "poll_feed", exc, expected=report.READ_ERRORS)
        log(f"site feed {url}: not read ({type(exc).__name__})")
        return 0
    log(f"site feed {url}: {n} posts queued for the goal")
    return n
