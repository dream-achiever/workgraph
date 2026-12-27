# SPDX-License-Identifier: Apache-2.0
"""Bookmarks on every scheduled run, and the report of what they gave (§38).

``daily`` is the scheduled step (``--bookmarks on``, the default, and
``--refs on`` for the network parts). Once a day it scans the bookmarks
again (new ones count from today, removed ones stop counting), routes recent
job ads to career and refreshes the whole-site sections. On every run it
reads a small slice of due bookmarks (``READ_PER_TICK``, at most
``READ_PER_DAY``) and syncs one due site, inside ``TICK_SECONDS``, so a
backlog clears over days and no run waits on it.

``coverage`` is ``study bookmarks coverage``: per site, what you bookmarked,
what was read, why the rest was not, what the site offers beyond your
bookmarks, what was saved, and what it gave (answers backed, cards,
problems). It is the evidence that bookmarks help, and the input that
shrinks a site's budget when they do not (``bookmarks_sites.SHRINK_DAYS``).
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Callable
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser import bookmarks, bookmarks_read, bookmarks_sites
from workgraph.agents.study.learnsites import sites

Log = Callable[[str], None]
READ_PER_TICK = 10  # the study job runs every 10 minutes: small slices
READ_PER_DAY = 300  # a backlog of thousands clears in about a week
SITES_PER_TICK = 1
TICK_SECONDS = 90.0


def daily(
    paths: HubPaths,
    online: bool,
    log: Log = lambda m: None,
    today: dt.date | None = None,
    get: Any = None,
) -> dict[str, Any]:
    """One daily pass; every step runs even when an earlier one fails."""
    from workgraph.agents.study.browser import bookmarks_assets

    today = today or clock.today()
    out: dict[str, Any] = {}
    steps: list[tuple[str, Callable[[], Any]]] = []
    from workgraph.agents.study.browser import bookmarks_watch

    if bookmarks.due(paths, today) or bookmarks_watch.changed(paths):
        steps.append(("scan", lambda: bookmarks.scan(paths, today=today)))
        steps.append(("jobs", lambda: bookmarks_assets.route_jobs(paths, today)))
        steps.append(("sections", lambda: bookmarks_sites.apply(paths, today, log)))
    left = READ_PER_DAY - read_today(paths, today)
    if online and left > 0:
        kw = {"get": get} if get else {}
        steps.append(
            (
                "read",
                lambda: bookmarks_read.read(
                    paths,
                    log=log,
                    today=today,
                    max_pages=min(READ_PER_TICK, left),
                    max_seconds=TICK_SECONDS / 2,
                    **kw,
                ),
            )
        )
    if online:
        kw2 = {"get": get} if get else {}
        steps.append(
            (
                "sites",
                lambda: bookmarks_sites.sync(
                    paths,
                    log=log,
                    only_due=True,
                    today=today,
                    max_sites=SITES_PER_TICK,
                    max_seconds=TICK_SECONDS / 2,
                    **kw2,
                ),
            )
        )
    for name, step in steps:
        try:
            out[name] = step()
        except (OSError, ValueError, KeyError) as exc:
            out[name] = f"failed: {exc}"
            log(f"bookmarks {name} skipped: {exc}")
    return out


def read_today(paths: HubPaths, today: dt.date) -> int:
    """Bookmarked pages tried today (read or failed)."""
    day = today.isoformat()
    return sum(
        1 for s in bookmarks_read.load(paths)["pages"].values() if s.get("at") == day
    )


def coverage(paths: HubPaths) -> list[dict[str, Any]]:
    """One row per site you bookmarked study pages on, most bookmarked first."""
    from workgraph.agents.study.browser import bookmarks_assets
    from workgraph.agents.study.learnsites import sites_auto

    state = bookmarks_read.load(paths)["pages"]
    saved: Counter[str] = Counter()
    mine: Counter[str] = Counter()
    for p in sites.pages(paths):
        host = sites.host_of(str(p["url"]))
        saved[host] += 1
        if p.get("bookmarked"):
            mine[host] += 1
    used = sites_auto.load(paths)["hosts"]
    synced = bookmarks_sites.last_sync(paths)
    configured = {sites.host_of(s["url"]): s for s in sites.load(paths)}
    cards: Counter[str] = Counter()
    for url, nums in bookmarks_assets.progress(paths)["cards"].items():
        cards[bookmarks.host_of(url)] += len(nums or [])
    probs = Counter(
        bookmarks.host_of(p["url"])
        for p in bookmarks_assets.problems(paths)
        if "related_to" not in p
    )
    rows: dict[str, dict[str, Any]] = {}
    for url, row in bookmarks.items(paths, "study"):
        host = str(row.get("host") or bookmarks.host_of(url))
        r = rows.setdefault(
            host,
            {
                "host": host,
                "bookmarked": 0,
                "read": 0,
                "failed": Counter(),
                "waiting": 0,
            },
        )
        r["bookmarked"] += 1
        s = state.get(url) or {}
        if row.get("type") not in bookmarks.READ_TYPES:
            continue
        if s.get("status") == "ok":
            r["read"] += 1
        elif s.get("status") == "failed":
            r["failed"][str(s.get("reason"))] += 1
        else:
            r["waiting"] += 1
    out = []
    for host, r in rows.items():
        site = configured.get(host) or {}
        last = synced.get(host) or {}
        out.append(
            {
                **r,
                "failed": dict(r["failed"]),
                "whole_site": bool(site),
                "sections": site.get("paths") or ([] if site else None),
                "budget": site.get("budget"),
                "offers": int(last.get("listed") or 0),
                "saved": saved[host],
                "saved_bookmarked": mine[host],
                "answers": int((used.get(host) or {}).get("used") or 0),
                "cards": cards[host],
                "problems": probs[host],
            }
        )
    out.sort(key=lambda r: (-r["bookmarked"], r["host"]))
    return out
