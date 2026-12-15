# SPDX-License-Identifier: Apache-2.0
"""Pages the index could not read properly (ADR-0077 §39, site doctor).

A page can be stored as read (``ok``) and still hold almost nothing: a
roadmap drawn by JavaScript (roadmap.sh: 215 characters, no link to any of its
138 topics, 2026-12-13), a PDF paper read as a few words, a blog's tag page
answered with an app shell. Search, coverage and the daily pack never see
what such a page holds, and the page's own goal score says only "thin page",
so nobody notices. This audit lists them every day in the site doctor report.

A page is listed when all of these hold:

- it matters: your bookmark, a start page (depth 0), or a page that leads to
  goal pages (``page_goal.hub`` >= ``HUB_MIN``);
- it holds under ``THIN_CHARS`` characters of text, or a PDF file's raw
  bytes of any length (Paxos Made Simple: 2,885 characters of noise);
- it links to fewer than ``LINKS_MIN`` pages (a short listing page that links
  its posts is fine: the crawl reads the posts);
- it is not read from the site's own data (``from_api``: a short LeetCode
  post read from its API is the whole post).

Each page gets the likely cause from its shape (PDF, tag page, sign-in page,
else JavaScript) and the fix to try. Read only: nothing is changed or
removed. Full list: ``doctor/unread.json``.
"""

from __future__ import annotations

import sqlite3
import urllib.parse
from typing import Any

THIN_CHARS = 400
LINKS_MIN = 3
HUB_MIN = 0.5
SAMPLES = 3  # pages shown per site in the report
SITES_SHOWN = 25  # sites shown in the report (the file has all)

CAUSES: dict[str, str] = {
    "pdf": "PDF read as almost no text: the PDF reader needs a fix",
    "listing": "tag or listing page without post links: needs a site reader",
    "signin": "a sign-in page stored as content: needs sign-in or skipping",
    "script": "page drawn by JavaScript: try `study site render <host>` "
    "or a site reader (like roadmap.sh)",
}


def cause(url: str) -> str:
    """The likely reason ``url`` was read as almost nothing (a CAUSES key)."""
    path = urllib.parse.urlsplit(url).path.lower()
    if path.endswith(".pdf"):
        return "pdf"
    if any(w in path for w in ("/login", "/signin", "/sign-in", "/signup")):
        return "signin"
    segs = [s for s in path.split("/") if s]
    if (
        "/tagged/" in path
        or "/tag/" in path
        or (segs and segs[-1] in ("blog", "articles", "posts", "learn", "practice"))
    ):
        return "listing"
    return "script"


def from_api(url: str) -> bool:
    """True when ``url`` is read from its site's own data (LeetCode GraphQL,
    GitHub raw files: ``siteindex_crawl.EMPTY_READERS``), never from the page
    the browser draws. Such a page holds the whole post even when short:
    leetcode.com listed 26 complete 27-370 character posts as "drawn by
    JavaScript" (2026-12-13)."""
    from workgraph.agents.study import bookmarks_readers as readers
    from workgraph.agents.study import siteindex_crawl as crawl

    host = urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")
    return crawl.page_by_page(host) and readers.reader_for(url) in crawl.EMPTY_READERS


def pages(con: sqlite3.Connection) -> list[dict[str, Any]]:
    """The pages of one index read as almost nothing that matter."""
    rows = con.execute(
        """
        SELECT p.url, p.title, length(coalesce(p.text, '')), p.bookmarked,
               p.depth,
               coalesce((SELECT max(g.hub) FROM page_goal g WHERE g.url = p.url), 0),
               (SELECT count(*) FROM edges e WHERE e.src = 'p:' || p.url),
               ltrim(coalesce(p.text, '')) LIKE '\\%PDF-%' ESCAPE '\\'
        FROM pages p
        WHERE p.status = 'ok' AND (
            length(coalesce(p.text, '')) < ?
            OR ltrim(coalesce(p.text, '')) LIKE '\\%PDF-%' ESCAPE '\\'
        )
        """,
        (THIN_CHARS,),
    ).fetchall()
    out = []
    for url, title, chars, marked, depth, hub, links, raw_pdf in rows:
        if links >= LINKS_MIN and not raw_pdf:
            continue  # a short listing page: its links are read
        if from_api(url):
            continue  # the site's own data: a short page really is short
        if not (marked or depth == 0 or float(hub or 0) >= HUB_MIN):
            continue  # an unimportant page: not worth a look
        why = (
            "your bookmark"
            if marked
            else (
                "a start page"
                if depth == 0
                else f"leads to goal pages ({float(hub):.2f})"
            )
        )
        out.append(
            {
                "url": url,
                "title": title or "",
                "chars": int(chars or 0),
                "links": int(links or 0),
                "matters": why,
                "cause": "pdf" if raw_pdf else cause(url),
            }
        )
    out.sort(key=lambda r: (r["matters"] != "your bookmark", r["url"]))
    return out


def lines(found: dict[str, list[dict[str, Any]]]) -> list[str]:
    """The report section for ``found`` (host -> pages)."""
    total = sum(len(v) for v in found.values())
    out = ["", "## Pages read as almost nothing (check these)", ""]
    if not total:
        return [*out, "None: every page that matters was read with its content."]
    by_cause: dict[str, int] = {}
    for rows in found.values():
        for r in rows:
            by_cause[r["cause"]] = by_cause.get(r["cause"], 0) + 1
    out.append(
        f"{total} pages on {len(found)} sites: "
        + ", ".join(
            f"{k} {v}" for k, v in sorted(by_cause.items(), key=lambda x: -x[1])
        )
    )
    for k in sorted(by_cause, key=lambda k: -by_cause[k]):
        out.append(f"- {k}: {CAUSES[k]}")
    out.append("")
    top = sorted(found.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    for host, rows in top[:SITES_SHOWN]:
        out.append(f"- {host}: {len(rows)}")
        out += [
            f"  - {r['url']} ({r['chars']} chars, {r['links']} links, "
            f"{r['matters']}; {r['cause']})"
            for r in rows[:SAMPLES]
        ]
    if len(top) > SITES_SHOWN:
        out.append(f"- ... and {len(top) - SITES_SHOWN} more sites (unread.json)")
    return out
