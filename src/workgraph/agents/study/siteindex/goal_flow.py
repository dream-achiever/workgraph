# SPDX-License-Identifier: Apache-2.0
"""Why the goal share moved: by reading pages, or by counting again.

``goal_pct`` = goal pages indexed / (those + goal links waiting in the
queue). Two things move it with no page read: a new goal version scores the
stored pages and links again (``frontier.rescore`` also puts every listed
goal link back in the queue), and the queue keeps only a site's best
``frontier.QUEUE_CAP`` links (``trim``; the rest wait in the site's list and
are not counted). It read 35.1%, 51.8% and 45.2% within a day (2026-12-26).

:func:`track` adds what each such step changed to the site's own counters
(meta ``goal_flow``, only ever added to). ``site status`` compares them and
the counts with the site doctor's last daily snapshot (:func:`since`); what
no counter explains is the crawl: pages read, links found.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Generator
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import store

META = "goal_flow"
PAGES, LINKS, CAP = "pages_rescored", "links_rescored", "queue_cap"
KEYS = (PAGES, LINKS, CAP)


def counters(con: sqlite3.Connection) -> dict[str, int]:
    """The site's counters: net change per cause since they began."""
    got = store.get_meta(con, META)
    got = got if isinstance(got, dict) else {}
    return {k: int(got.get(k) or 0) for k in KEYS}


@contextlib.contextmanager
def track(con: sqlite3.Connection, links: str = LINKS) -> Generator[None]:
    """Add what the block changes: goal pages indexed to ``PAGES``, goal
    links waiting to ``links`` (:data:`LINKS` or :data:`CAP`)."""
    from workgraph.agents.study.siteindex import metrics

    pages, unread = metrics.goal_indexed(con), metrics.goal_unread(con)
    yield
    d_pages = metrics.goal_indexed(con) - pages
    d_links = metrics.goal_unread(con) - unread
    if d_pages or d_links:
        now = counters(con)
        now[PAGES] += d_pages
        now[links] += d_links
        store.set_meta(con, META, now)


def since(
    rows: list[dict[str, Any]], before: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """The change from ``before`` (a doctor snapshot, host -> raw row) to
    ``rows`` (``query.status``, raw goal counts), split by cause. Sites whose
    old row has no counters are ``untraced``: their change is not split."""
    from workgraph.agents.study.siteindex import metrics

    def n(r: dict[str, Any], key: str) -> int:
        return int(r.get(key) or 0)

    out: dict[str, Any] = {
        "was": metrics.totals([dict(r) for r in before.values()]),
        "now": metrics.totals(rows),
        "added": [0, 0, 0],  # sites, goal pages, goal links
        "removed": [0, 0, 0],
        "untraced": [0, 0, 0],
        "crawl": [0, 0],  # goal pages, goal links
        **dict.fromkeys(KEYS, 0),
    }
    have = set()
    for r in rows:
        have.add(r["host"])
        old = before.get(r["host"])
        d = [n(r, k) - n(old or {}, k) for k in ("goal_indexed", "goal_unread")]
        if old is None or not isinstance(old.get(META), dict):
            e = out["added" if old is None else "untraced"]
            if old is None or any(d):
                e[0], e[1], e[2] = e[0] + 1, e[1] + d[0], e[2] + d[1]
            continue
        flow = {k: n(r.get(META) or {}, k) - n(old[META], k) for k in KEYS}
        for k in KEYS:
            out[k] += flow[k]
        out["crawl"][0] += d[0] - flow[PAGES]
        out["crawl"][1] += d[1] - flow[LINKS] - flow[CAP]
    for h, old in before.items():
        if h not in have:
            e = out["removed"]
            e[0] += 1
            e[1] -= n(old, "goal_indexed")
            e[2] -= n(old, "goal_unread")
    return out


def last(paths: HubPaths) -> tuple[str, dict[str, dict[str, Any]]]:
    """(day, rows) of the site doctor's newest daily snapshot that holds
    goal counts (older ones have none); ("", {}) without one."""
    from workgraph.state import read_json

    days = store.root(paths) / "doctor" / "days"
    for p in sorted(days.glob("*.json"), reverse=True):
        try:
            got = read_json(p, default={})
        except OSError:
            continue
        if isinstance(got, dict) and any("goal_indexed" in r for r in got.values()):
            return p.stem, got
    return "", {}


def status_line(paths: HubPaths, rows: list[dict[str, Any]]) -> str:
    """:func:`line` for ``rows`` against :func:`last`; "" without one."""
    day, before = last(paths)
    return line(since(rows, before), day) if before else ""


def line(got: dict[str, Any], day: str) -> str:
    """One paragraph for ``site status``; "" when nothing moved."""
    was, now = got["was"], got["now"]
    if all(was[k] == now[k] for k in ("goal_indexed", "goal_unread")):
        return ""
    parts = [
        f"crawl {got['crawl'][0]:+d} pages, {got['crawl'][1]:+d} links",
        f"scored again {got[PAGES]:+d} pages, {got[LINKS]:+d} links",
        f"queue limit {got[CAP]:+d} links",
    ]
    for key, words in (
        ("added", "new sites"),
        ("removed", "sites removed"),
        ("untraced", "sites not traced yet at that time"),
    ):
        sites, pages, links = got[key]
        if sites:
            parts.append(f"{sites} {words} {pages:+d} pages, {links:+d} links")
    return (
        f"goal {was['goal_pct']}% -> {now['goal_pct']}% since the doctor's "
        f"snapshot of {day} (goal pages indexed "
        f"{now['goal_indexed'] - was['goal_indexed']:+d}, goal links waiting "
        f"{now['goal_unread'] - was['goal_unread']:+d}): " + "; ".join(parts)
    )
