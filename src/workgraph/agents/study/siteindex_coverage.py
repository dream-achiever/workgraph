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

import sqlite3
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_inventory as inv
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_terms as terms
from workgraph.agents.study.siteindex_extract import host_of
from workgraph.agents.study.siteindex_goal import Goal


def _fts(stems: list[str]) -> str:
    return " ".join(f'"{w}"*' for w in stems if w.isalnum())


def _site(con: sqlite3.Connection) -> dict[str, Any]:
    read = con.execute(
        "SELECT COUNT(*) FROM pages WHERE status='ok' AND content>=?", (score.RELEVANT,)
    ).fetchone()[0]
    unread = len(inv.unread(con, score.RELEVANT))
    sat = [r[0] for r in con.execute("SELECT area FROM sections WHERE saturated=1")]
    total = read + unread
    return {
        "relevant_read": read,
        "relevant_unread": unread,
        "recall": round(read / total, 2) if total else None,
        "saturated": sat,
        "dormant": con.execute("SELECT COUNT(*) FROM pages WHERE dormant=1").fetchone()[
            0
        ],
        "duplicates": con.execute(
            "SELECT COUNT(*) FROM pages WHERE status='duplicate'"
        ).fetchone()[0],
        "goal_run": store.get_meta(con, "goal_run") or {},
    }


def coverage(paths: HubPaths, goals: list[Goal], host: str = "") -> dict[str, Any]:
    hosts = [h for h in store.hosts(paths) if host.lower() in h]
    out: dict[str, Any] = {"goals": [], "sites": {}}
    found: dict[tuple[str, str], list[tuple[float, str, str, str]]] = {}
    for h in hosts:
        with store.connect(paths, h, create=False) as con:
            out["sites"][h] = _site(con)
            for g in goals:
                for t in g.topics:
                    q = _fts(t["stems"])
                    if not q:
                        continue
                    try:
                        rows = con.execute(
                            "SELECT f.url, p.title, g.content FROM fts f "
                            "JOIN page_goal g ON g.url=f.url AND g.goal=? "
                            "JOIN pages p ON p.url=f.url "
                            "WHERE fts MATCH ? AND g.content>=? "
                            "ORDER BY g.content DESC, bm25(fts) LIMIT 3",
                            (g.name, f"{{title headings}} : ({q})", score.RELEVANT),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    found.setdefault((g.name, t["label"]), []).extend(
                        (r[2], r[0], r[1] or r[0], h) for r in rows
                    )
    for g in goals:
        topics, gaps = [], []
        for t in g.topics:
            rows = sorted(found.get((g.name, t["label"]), []), reverse=True)
            topics.append(
                {
                    "topic": t["label"],
                    "pages": len(rows),
                    "best": {"url": rows[0][1], "title": rows[0][2], "site": rows[0][3]}
                    if rows
                    else None,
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
    from workgraph.agents.study import bookmarks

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
