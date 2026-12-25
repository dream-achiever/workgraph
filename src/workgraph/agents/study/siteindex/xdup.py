# SPDX-License-Identifier: Apache-2.0
"""The same article on two of your websites (ADR-0077 §39.4).

A post on its author's blog is often copied to Medium, dev.to or a company
blog. Inside one site ``siteindex_dedup`` keeps one copy; across sites
``mark`` compares the text fingerprints (simhash, ``dedup.NEAR`` bits) of
every kept page. Fingerprints are split into four 16-bit bands, so only
pages sharing a band are compared (two fingerprints within 3 bits always
share one). Of a pair, the page kept is the bookmarked one, else the one of
better quality, else the earlier URL; the other gets ``xcanon`` = the kept
URL. Its own index is untouched otherwise: search still finds it, but the
coverage grid and the learning route count the article once.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import dedup, store

MIN_CHARS = 1800  # short pages (problems, lists) share boilerplate: not compared


def _pages(paths: HubPaths) -> list[dict[str, Any]]:
    out = []
    for h in store.hosts(paths):
        try:
            with store.connect(paths, h, create=False) as con:
                rows = con.execute(
                    "SELECT url, hash, bookmarked, quality, LENGTH(text) AS n "
                    "FROM pages WHERE status='ok' AND hash!=''"
                ).fetchall()
        except (OSError, sqlite3.Error):
            continue
        for r in rows:
            if int(r["n"] or 0) < MIN_CHARS:
                continue
            out.append(
                {
                    "host": h,
                    "url": r["url"],
                    "hash": r["hash"],
                    "keep": (int(r["bookmarked"] or 0), float(r["quality"] or 0)),
                }
            )
    return out


def pairs(pages: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Near-identical pages on different sites (each pair once)."""
    bands: dict[tuple[int, str], list[int]] = {}
    for i, p in enumerate(pages):
        for b in range(4):
            bands.setdefault((b, p["hash"][b * 4 : b * 4 + 4]), []).append(i)
    seen: set[tuple[int, int]] = set()
    out = []
    for idx in bands.values():
        if len(idx) < 2 or len(idx) > 200:  # a huge bucket is boilerplate
            continue
        for a_i, a in enumerate(idx):
            for b in idx[a_i + 1 :]:
                key = (min(a, b), max(a, b))
                pa, pb = pages[key[0]], pages[key[1]]
                if key in seen or pa["host"] == pb["host"]:
                    continue
                seen.add(key)
                if dedup.distance(pa["hash"], pb["hash"]) <= dedup.NEAR:
                    out.append((pa, pb))
    return out


def _moved_away(paths: HubPaths) -> set[str]:
    """Hosts the alive check (or ``study site alive --move``) found moved."""
    from workgraph.agents.study.siteindex import alive

    try:
        states = alive.load(paths)
    except (OSError, ValueError):
        return set()
    return {h for h, v in states.items() if (v or {}).get("state") == "moved"}


def mark(paths: HubPaths) -> dict[str, int]:
    """Set ``xcanon`` on the copies; counts of pairs and pages marked."""
    pages = _pages(paths)
    keep_of: dict[str, str] = {}
    by_url = {p["url"]: p for p in pages}
    gone = _moved_away(paths)
    for a, b in pairs(pages):
        # a copy on a host that moved (alive ``moved``: github.blog redirects
        # every post to blog.github.com) gives way to the live host's copy
        win, lose = sorted(
            (a, b),
            key=lambda p: (p["host"] in gone, -p["keep"][0], -p["keep"][1], p["url"]),
        )
        keep_of[str(lose["url"])] = str(keep_of.get(win["url"]) or win["url"])
    marked = 0
    for h in store.hosts(paths):  # every index: old marks may be stale
        with store.connect(paths, h, create=False) as con:
            con.execute("UPDATE pages SET xcanon='' WHERE xcanon!=''")
            for url, keep in keep_of.items():
                if by_url[url]["host"] == h:
                    store.update_page(con, url, xcanon=keep)
                    marked += 1
    return {"pairs": len(keep_of), "marked": marked}
