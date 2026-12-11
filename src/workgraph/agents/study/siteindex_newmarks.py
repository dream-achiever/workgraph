# SPDX-License-Identifier: Apache-2.0
"""Sites of new bookmarks are indexed first (ADR-0077 §39.6).

A bookmark you just added is the clearest sign of what you want to learn
now, but the index runs sites in goal-gap order, one slice per site per
day, so a new bookmark could wait days. Each run now:

- finds **new, unread bookmarks**: first seen in the last ``FRESH_DAYS``
  days (``bookmarks.scan`` sets ``first_seen``), not from the very first
  scan (that is your whole history, not news), and not yet read into the
  site's index (no ``pages`` row);
- puts their sites at the front of the run, even a site read earlier today
  (``siteindex_run`` skips its one-slice-a-day rule for them). The crawl
  already queues a bookmark added since the site's first run at the highest
  priority (``siteindex_crawl``), so the new page is read first.

A site you chose to skip (``siteindex_signin.choices``) is never put first:
a shopping bookmark on flipkart.com was announced "new bookmarks first" in
every run for days, then skipped by the run (2026-12-11).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_extract import norm_url

FRESH_DAYS = 7


def fresh_urls(paths: HubPaths, today: dt.date) -> set[str]:
    """New bookmarks of the last ``FRESH_DAYS`` days (normalised URLs)."""
    from workgraph.agents.study import bookmarks

    rows = bookmarks.items(paths)
    seen = [str(r.get("first_seen") or "") for _, r in rows if r.get("first_seen")]
    if not seen:
        return set()
    first_scan = min(seen)  # everything found then was already there
    since = (today - dt.timedelta(days=FRESH_DAYS)).isoformat()
    return {
        norm_url(u)
        for u, r in rows
        if (d := str(r.get("first_seen") or "")) and d > first_scan and d >= since
    }


def _unread(paths: HubPaths, host: str, urls: list[str]) -> list[str]:
    if store.folder(paths, host).name not in store.hosts(paths):
        return urls  # never indexed: all unread
    with store.connect(paths, host, create=False) as con:
        return [
            u
            for u in urls
            if con.execute("SELECT 1 FROM pages WHERE url=?", (u,)).fetchone() is None
        ]


def first(
    paths: HubPaths, chosen: list[dict[str, Any]], today: dt.date
) -> list[dict[str, Any]]:
    """``chosen`` with the sites of new, unread bookmarks first (their
    ``fresh`` = how many), the rest in their order."""
    new = fresh_urls(paths, today)
    if not new:
        return chosen
    from workgraph.agents.study import siteindex_signin as signin

    picked = signin.choices(paths)
    front, rest = [], []
    for s in chosen:
        if picked.get(s["host"]) == "skip":
            rest.append(s)
            continue
        mine = [u for u in (norm_url(x) for x in s.get("seeds") or []) if u in new]
        unread = _unread(paths, s["host"], mine) if mine else []
        if unread:
            front.append(s | {"fresh": len(unread)})
        else:
            rest.append(s)
    return front + rest
