# SPDX-License-Identifier: Apache-2.0
"""Website-index pages back the daily answers (ADR-0077 §39.9).

The site index reads your bookmarked websites and keeps the pages that serve
your goal (``page_goal``). The daily answers were grounded only on the
learning-site library (``sites.matching``) and Wikipedia, so thousands of
goal-scored pages from the sites you chose never reached them. Here, for the
day's concept, the best index pages join the sources (``refs.with_sites``):

- the concept's words must all be in the page's title or headings (FTS5,
  whole words, so Porter stems query and page alike) and at least half of
  them in the title (a tag page or roundup names them only in headings);
- only public pages (``signed=0``): the notes are committed and may be
  pushed, so text from behind a sign-in or a paywall never reaches them;
- when the site has goal scores, the page must be relevant to a goal
  (``content >= RELEVANT``); listing pages (a course or blog index, a
  problem list, a roadmap) and stubs are left out;
- best first: title fit, then goal score, then bookmarked; one page per site.

Local and read-only: nothing is fetched, nothing is written.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import kb
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_extract import LISTING

GROUND_K = 2  # index pages added to one concept's sources
PER_SITE = 1  # from one site, so one big site does not crowd out the rest
TITLE_MIN = 0.75  # share of the concept's words in the title: ranked first
FIT_MIN = 0.5  # below this share in the title the page is left out
RELEVANT = 0.5  # same bar as siteindex_score.RELEVANT
MIN_TEXT = 1500  # characters: shorter pages are stubs or link lists


def _query(words: list[str]) -> str:
    return " AND ".join(f'"{w}"' for w in words[:8] if w.isalnum())


def _site(con: sqlite3.Connection, q: str, words: list[str]) -> list[dict[str, Any]]:
    scored = con.execute("SELECT 1 FROM page_goal LIMIT 1").fetchone() is not None
    rows = con.execute(
        "SELECT p.url, p.title, p.text, p.kind, p.bookmarked, "
        "(SELECT MAX(content) FROM page_goal g WHERE g.url=p.url) AS goal "
        "FROM fts f JOIN pages p ON p.url=f.url "
        "WHERE fts MATCH ? AND p.status='ok' AND p.signed=0 AND p.archived=0 "
        "ORDER BY bm25(fts, 0, 4.0, 2.0, 1.0) LIMIT 12",
        (f"{{title headings}} : ({q})",),
    ).fetchall()
    out = []
    for url, title, text, kind, marked, goal in rows:
        if (kind or "") in LISTING or len(text or "") < MIN_TEXT:
            continue
        if scored and (goal is None or goal < RELEVANT):
            continue
        fit = kb.lexical(words, str(title or ""), "")
        if fit < FIT_MIN:  # headings only: tag pages, link roundups
            continue
        out.append(
            {
                "url": url,
                "title": title or url,
                "text": text,
                "fit": fit,
                "goal": float(goal or 0.0),
                "bookmarked": bool(marked),
                "rank": (fit >= TITLE_MIN, fit, float(goal or 0.0), bool(marked)),
            }
        )
    out.sort(key=lambda r: r["rank"], reverse=True)
    return out[:PER_SITE]


def pages_for(
    paths: HubPaths, concept: str, k: int = GROUND_K, skip: set[str] | None = None
) -> list[dict[str, Any]]:
    """The ``k`` index pages that best back ``concept`` (url, title, text,
    host, goal), best first; urls in ``skip`` are left out."""
    words = kb.terms(concept)
    q = _query(words)
    if not q or k <= 0:
        return []
    skip = skip or set()
    found: list[dict[str, Any]] = []
    for host in store.hosts(paths):
        try:
            with store.connect(paths, host, create=False) as con:
                found += [r | {"host": host} for r in _site(con, q, words)]
        except (OSError, sqlite3.Error):
            continue
    found = [r for r in found if r["url"] not in skip]
    found.sort(key=lambda r: r["rank"], reverse=True)
    return found[:k]
