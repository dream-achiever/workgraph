# SPDX-License-Identifier: Apache-2.0
"""How completely the website indexes cover each goal (ADR-0077 §39).

- per goal topic: relevant pages found across your sites and the best one;
- per site: relevant pages read, listed URLs that look relevant but are not
  read yet, and the **recall estimate** (read / (read + still unread));
  sections that stopped because they no longer gave goal pages;
- **gaps**: goal topics no indexed page covers, with bookmarked sites not
  indexed yet whose bookmark titles name the topic;
- ``rank``: search results kept to the pages relevant to a goal.
"""

from __future__ import annotations

import functools
import sqlite3
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import inventory as inv
from workgraph.agents.study.siteindex import score, senses, store, terms
from workgraph.agents.study.siteindex.extract import host_of
from workgraph.agents.study.siteindex.goal import Goal

PER_SITE = 3  # best pages per topic kept from one site
# a page whose own title names the topic ranks before one that only lists it
# in its headings (a sidebar of every DSA topic made "Two Pointer" the best
# page for heaps, backtracking and linked lists, 2026-12-08)
TITLE_FIRST = 1.0


def _about(
    con: sqlite3.Connection, goals: list[Goal]
) -> dict[tuple[str, str], list[tuple[float, str, str]]]:
    """(goal, topic) -> up to ``PER_SITE`` relevant pages of this site whose
    title or headings hold every word of the topic, best first: pages whose
    own title names the topic (+``TITLE_FIRST``), then by goal score.

    Matched with the scorer's own stems (``terms.match``, ``senses.fits``),
    not FTS5: the index stems with Porter (``dynamic`` -> ``dynam``), so a
    prefix query on workgraph's stems (``"dynamic"*``, ``"performanc"*``)
    never matched and coverage showed false gaps (2026-11-30)."""
    by = {g.name: g for g in goals}
    out: dict[tuple[str, str], list[tuple[float, str, str]]] = {}
    rows = con.execute(
        "SELECT g.goal, p.url, p.title, p.headings, g.content FROM page_goal g "
        "JOIN pages p ON p.url=g.url WHERE g.content>=? ORDER BY g.content DESC",
        (score.RELEVANT,),
    ).fetchall()
    for goal, url, title, heads, content in rows:
        g = by.get(goal)
        if g is None:
            continue
        own = set(terms.words(title or ""))
        bag = own | set(terms.words(heads or ""))
        for t in g.topics:
            stems = tuple(t["stems"])
            if not stems or terms.match(stems, bag) < 1.0 or not senses.fits(t, bag):
                continue
            named = terms.match(stems, own) >= 1.0  # the page is about it
            got = out.setdefault((g.name, t["label"]), [])
            got.append((content + (TITLE_FIRST if named else 0.0), url, title or url))
    for key, got in out.items():  # pages named after the topic first
        out[key] = sorted(got, key=lambda r: -r[0])[:PER_SITE]
    return out


def _site(con: sqlite3.Connection) -> dict[str, Any]:
    """One site's goal coverage. read, unread and recall are the counts of
    ``site status`` (``metrics.goal_indexed``, ``goal_unread``, ``goal_pct``):
    before 2026-12-26 they had their own formula and rounding, so a site with
    one goal page left showed "recall 100% (1 unread)". ``listed_unread`` keeps
    the old unread count: listed links at RELEVANT not read yet (inventory)."""
    from workgraph.agents.study.siteindex import metrics

    read, unread = metrics.goal_indexed(con), metrics.goal_unread(con)
    sat = [r[0] for r in con.execute("SELECT area FROM sections WHERE saturated=1")]
    total = read + unread
    pct = metrics.goal_pct(read, unread)
    return {
        "relevant_read": read,
        "relevant_unread": unread,
        "listed_unread": len(inv.unread(con, score.RELEVANT)),
        "goal_pct": pct,
        # 0-1 as before; 1.0 only when no goal page is left
        "recall": round(pct / 100.0, 3) if total else None,
        "saturated": sat,
        "dormant": con.execute("SELECT COUNT(*) FROM pages WHERE dormant=1").fetchone()[
            0
        ],
        "duplicates": con.execute(
            "SELECT COUNT(*) FROM pages WHERE status='duplicate'"
        ).fetchone()[0],
        "goal_run": store.get_meta(con, "goal_run") or {},
    }


def uncovered(paths: HubPaths, goals: list[Goal]) -> set[tuple[str, str]]:
    """(goal, topic label) pairs no relevant page's title or headings name:
    the gaps ``coverage`` reports, without its bookmark suggestions."""
    from workgraph.agents.study.siteindex import plan_cache

    def named(host: str) -> list[list[str]]:
        with store.connect(paths, host, create=False) as con:
            return sorted([g, t] for g, t in _about(con, goals))

    key = plan_cache.goals_key(goals)
    have: set[tuple[str, str]] = set()
    for h in store.hosts(paths):
        try:
            rows = plan_cache.rows(
                paths, h, "covered", key, functools.partial(named, h)
            )
        except (OSError, sqlite3.Error):
            continue
        have |= {(g, t) for g, t in rows}
    return {(g.name, t["label"]) for g in goals for t in g.topics} - have


def coverage(paths: HubPaths, goals: list[Goal], host: str = "") -> dict[str, Any]:
    hosts = [h for h in store.hosts(paths) if host.lower() in h]
    out: dict[str, Any] = {"goals": [], "sites": {}}
    found: dict[tuple[str, str], list[tuple[float, str, str, str]]] = {}
    for h in hosts:
        with store.connect(paths, h, create=False) as con:
            out["sites"][h] = _site(con)
            for key, hits in _about(con, goals).items():
                found.setdefault(key, []).extend((c, u, t, h) for c, u, t in hits)
    for g in goals:
        topics, gaps = [], []
        for t in g.topics:
            rows = sorted(found.get((g.name, t["label"]), []), reverse=True)
            topics.append(
                {
                    "topic": t["label"],
                    "pages": len(rows),
                    "best": (
                        {"url": rows[0][1], "title": rows[0][2], "site": rows[0][3]}
                        if rows
                        else None
                    ),
                }
            )
            if not rows:
                gaps.append(t)
        covered = sum(1 for x in topics if x["pages"])
        out["goals"].append(
            {
                **g.as_dict(),
                "covered": covered,
                "of": len(topics),
                "topics": topics,
                "gaps": [
                    {"topic": t["label"], "try": suggest(paths, t["stems"], hosts)}
                    for t in gaps
                ],
            }
        )
    return out


def suggest(
    paths: HubPaths, stems: list[str], indexed: list[str], k: int = 3
) -> list[str]:
    """Bookmarked hosts not indexed yet whose bookmark titles name the topic."""
    from workgraph.agents.study.browser import bookmarks

    want, seen = set(stems), {h.removeprefix("www.") for h in indexed}
    hits: dict[str, int] = {}
    for url, row in bookmarks.items(paths):
        h = str(row.get("host") or host_of(url)).removeprefix("www.")
        if h in seen:
            continue
        bag = set(terms.words(f"{row.get('title') or ''} {terms.slug_words(url)}"))
        if want <= bag:
            hits[h] = hits.get(h, 0) + 1
    return [h for h, _ in sorted(hits.items(), key=lambda x: (-x[1], x[0]))[:k]]


def db_host(paths: HubPaths, url: str) -> str:
    """The index holding ``url`` ("" none): its host, or the parent domain
    for a blog./learn. subdomain read as part of its site."""
    h = host_of(url)
    have = set(store.hosts(paths))
    for cand in (h, h.split(".", 1)[1] if h.count(".") >= 2 else ""):
        if cand and store.folder(paths, cand).name in have:
            return cand
    return ""


def rank(
    paths: HubPaths, rows: list[dict[str, Any]], goal: str
) -> list[dict[str, Any]]:
    """Search results relevant to ``goal`` ("" none, "*" any goal), best
    first, each with its goal score."""
    if not goal:
        return rows
    kept = []
    for r in rows:
        h = db_host(paths, r["url"])
        if not h:
            continue
        try:
            with store.connect(paths, h, create=False) as con:
                sql = "SELECT MAX(content) FROM page_goal WHERE url=?"
                args: tuple[Any, ...] = (r["url"],)
                if goal != "*":
                    sql, args = sql + " AND goal=?", (r["url"], goal)
                got = con.execute(sql, args).fetchone()
        except (OSError, sqlite3.Error):
            continue
        if got and got[0] is not None and got[0] >= score.RELEVANT:
            kept.append({**r, "goal_score": round(float(got[0]), 2)})
    return sorted(kept, key=lambda r: -r["goal_score"])
