# SPDX-License-Identifier: Apache-2.0
"""Ask the site indexes, like ``codegraph explore`` asks a repo (ADR-0077 §39).

- ``explore``: full-text search over every indexed site (or one): the best
  passages with their page, kind, level and where they sit (the course they
  belong to, the next lesson);
- ``path``: a learning path from one page or topic to another along
  ``next`` / ``prereq`` / ``contains`` / ``links`` / ``covers`` edges;
- ``explain``: one topic across all your sites, foundation to expert, with
  its interview questions and cheatsheet entries;
- ``offers``: one site's map (offerings, core topics, clusters, courses,
  last run, sign-in);
- ``status``: every index in one table.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from collections import deque
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import kb
from workgraph.agents.study import siteindex_graph as graph
from workgraph.agents.study import siteindex_store as store

TIER_ORDER = {"foundation": 0, "intermediate": 1, "expert": 2}
MAX_PATH = 12
# page states that are not failures: read, behind a sign-in (the "wall"
# column), gone, or an outcome that never comes back (duplicate, robots.txt,
# offscope: a company-site or interview page outside what is read, by design;
# empty: a site reader found nothing on it; gaveup: failed every retry, 1-38
# days apart)
NOT_FAILED = frozenset(
    {
        "ok",
        "signin",
        "gone",
        "duplicate",
        "robots",
        "skipped",
        "offscope",
        "empty",
        "gaveup",
    }
)


# outcomes shown under "not failures" in ``study site status``
OUTCOMES = ("duplicate", "robots", "skipped", "offscope", "empty", "gaveup")


def _fts_query(text: str) -> str:
    words = kb.terms(text) or re.findall(r"[a-z0-9]+", text.lower())
    return " OR ".join(f'"{w}"' for w in words[:12])


def _hosts(paths: HubPaths, host: str = "") -> list[str]:
    all_ = store.hosts(paths)
    if not host:
        return all_
    want = store.folder(paths, host).name
    return [h for h in all_ if h == want or h.endswith("." + want)]


def explore(
    paths: HubPaths, query: str, host: str = "", k: int = 8
) -> list[dict[str, Any]]:
    q = _fts_query(query)
    if not q:
        return []
    found: list[dict[str, Any]] = []
    for h in _hosts(paths, host):
        with store.connect(paths, h, create=False) as con:
            try:
                rows = con.execute(
                    "SELECT f.url, f.title, bm25(fts, 0, 4.0, 2.0, 1.0) score, "
                    "snippet(fts, 3, '[', ']', ' … ', 40) snip, p.kind, p.tier, "
                    "p.archived, p.signed FROM fts f JOIN pages p ON p.url=f.url "
                    "WHERE fts MATCH ? ORDER BY score LIMIT ?",
                    (q, k),
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for r in rows:
                found.append(dict(r) | {"host": h} | _where(con, r["url"]))
    found.sort(key=lambda r: r["score"])
    return found[:k]


def _where(con: sqlite3.Connection, url: str) -> dict[str, Any]:
    node = con.execute(
        "SELECT parent FROM nodes WHERE id=?", (graph.pid(url),)
    ).fetchone()
    out: dict[str, Any] = {}
    if node and node["parent"]:
        par = con.execute(
            "SELECT title, url FROM nodes WHERE id=?", (node["parent"],)
        ).fetchone()
        if par:
            out["in"] = {"title": par["title"], "url": par["url"]}
    nxt = con.execute(
        "SELECT n.title, n.url FROM edges e JOIN nodes n ON n.id=e.dst "
        "WHERE e.src=? AND e.rel='next' LIMIT 1",
        (graph.pid(url),),
    ).fetchone()
    if nxt:
        out["next"] = {"title": nxt["title"], "url": nxt["url"]}
    return out


def _find(con: sqlite3.Connection, text: str) -> str:
    """Node id for a URL, a topic or a page title."""
    if text.startswith(("http://", "https://")):
        from workgraph.agents.study.siteindex_extract import norm_url

        return graph.pid(norm_url(text))
    low = text.lower().strip()
    row = con.execute("SELECT id FROM nodes WHERE id=?", (f"t:{low}",)).fetchone()
    if row:
        return str(row[0])
    row = con.execute(
        "SELECT id FROM nodes WHERE kind NOT IN ('question','cheat','video') "
        "AND lower(title) LIKE ? ORDER BY length(title) LIMIT 1",
        (f"%{low}%",),
    ).fetchone()
    return str(row[0]) if row else ""


def path(paths: HubPaths, host: str, start: str, end: str) -> list[dict[str, Any]]:
    """Shortest learning path from ``start`` to ``end`` inside one site."""
    for h in _hosts(paths, host)[:1]:
        with store.connect(paths, h, create=False) as con:
            a, b = _find(con, start), _find(con, end)
            if not a or not b:
                return []
            nxt: dict[str, list[str]] = {}
            for src, dst, rel in con.execute("SELECT src, dst, rel FROM edges"):
                nxt.setdefault(src, []).append(dst)
                if rel == "covers":  # a topic leads to the pages covering it
                    nxt.setdefault(dst, []).append(src)
            prev: dict[str, str] = {a: ""}
            todo = deque([a])
            while todo and b not in prev:
                cur = todo.popleft()
                for n in nxt.get(cur, []):
                    if n not in prev:
                        prev[n] = cur
                        todo.append(n)
            if b not in prev:
                return []
            chain = [b]
            while prev[chain[-1]]:
                chain.append(prev[chain[-1]])
            chain.reverse()
            out = []
            for nid in chain[: MAX_PATH * 2]:
                n = con.execute(
                    "SELECT kind, title, url FROM nodes WHERE id=?", (nid,)
                ).fetchone()
                out.append(dict(n) if n else {"kind": "page", "title": nid, "url": ""})
            return out
    return []


def _off_goal(con: sqlite3.Connection, url: str, scored: bool) -> bool:
    """A page of a goal-scored site that is relevant to none of the goals."""
    if not scored:
        return False
    from workgraph.agents.study.siteindex_score import RELEVANT

    got = con.execute(
        "SELECT MAX(content) FROM page_goal WHERE url=?", (url,)
    ).fetchone()
    return not (got and got[0] is not None and got[0] >= RELEVANT)


def explain(
    paths: HubPaths, topic: str, k: int = 12, goal_only: bool = False
) -> dict[str, Any]:
    """Pages, questions and cheats on ``topic``; ``goal_only``: only from
    pages relevant to a goal (in sites with goal scores)."""
    t = " ".join(topic.lower().split())
    try:
        data = json.loads(graph.topics_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    where = dict(data.get(t) or {})
    pages: list[dict[str, Any]] = []
    questions: list[dict[str, Any]] = []
    cheats: list[dict[str, Any]] = []
    for h in _hosts(paths):
        with store.connect(paths, h, create=False) as con:
            rows = con.execute(
                "SELECT p.url, p.title, p.kind, p.tier FROM edges e "
                "JOIN pages p ON 'p:'||p.url=e.src WHERE e.rel='covers' AND e.dst=? "
                "AND p.status='ok'",
                (f"t:{t}",),
            ).fetchall()
            rows += con.execute(
                "SELECT url, title, kind, tier FROM pages WHERE status='ok' AND "
                "lower(title) LIKE ? LIMIT 20",
                (f"%{t}%",),
            ).fetchall()
            scored = goal_only and (
                con.execute("SELECT 1 FROM page_goal LIMIT 1").fetchone() is not None
            )
            rows = [r for r in rows if not _off_goal(con, r["url"], scored)]
            for r in rows:
                pages.append(dict(r) | {"host": h})
            if rows:
                where.setdefault(h, len(rows))
            for kind, bucket in (("question", questions), ("cheat", cheats)):
                for n in con.execute(
                    "SELECT title, url, data FROM nodes WHERE kind=? AND "
                    "lower(title) LIKE ? LIMIT 10",
                    (kind, f"%{t}%"),
                ):
                    if _off_goal(con, n["url"], scored):
                        continue
                    item = {"text": n["title"], "url": n["url"], "host": h}
                    if kind == "cheat":
                        item["back"] = json.loads(n["data"] or "{}").get("back", "")
                    bucket.append(item)
    seen: set[str] = set()
    uniq = []
    for p in sorted(
        pages, key=lambda p: (TIER_ORDER.get(p["tier"] or "", 1), p["title"] or "")
    ):
        if p["url"] not in seen:
            seen.add(p["url"])
            uniq.append(p)
    return {
        "topic": t,
        "sites": where,
        "pages": uniq[:k],
        "questions": questions[:k],
        "cheats": cheats[:k],
    }


def offers(paths: HubPaths, host: str) -> dict[str, Any]:
    for h in _hosts(paths, host)[:1]:
        with store.connect(paths, h, create=False) as con:
            out = {"host": h, **store.counts(con)}
            for key in (
                "offerings",
                "core",
                "clusters",
                "courses",
                "last_run",
                "account",
                "signin",
                "site",
            ):
                out[key] = store.get_meta(con, key)
            return out
    raise FileNotFoundError(f"no index for {host} (run `study site index {host}`)")


def refused(con: sqlite3.Connection) -> dict[str, int]:
    """Failed pages every fix of workgraph already tried, by cause: a bot
    block (stored only after the site's feed, API and the Internet Archive all
    missed) or a passing failure whose retry was read and failed again
    (``siteindex_outage`` try count, not waiting in the queue). Bot blocks are
    read again weekly; passing failures after 7 and 30 days, then monthly
    for goal pages (``siteindex_outage.goal_page``), others given up.
    ``status`` shows them apart from failures workgraph can still fix.
    """
    from workgraph.agents.study import siteindex_outage as outage

    tries = store.get_meta(con, outage.FAILED_META) or {}
    out: dict[str, int] = {}
    marks = ",".join("?" * len(outage.FAILED))
    for url, st in con.execute(
        f"SELECT url, status FROM pages WHERE (status='blocked' "
        f"OR (status IN ({marks}) AND bookmarked=0)) "
        "AND url NOT IN (SELECT url FROM queue WHERE via='retry')",
        outage.FAILED,
    ):
        if st in NOT_FAILED:
            continue  # "signin" is a wall, not a failure
        if st == "blocked" or int(tries.get(url, 0) or 0) >= 1:
            out[st] = out.get(st, 0) + 1
    return out


def status(paths: HubPaths) -> list[dict[str, Any]]:
    from workgraph.agents.study import siteindex_goal_index as gidx

    out = []
    strict = gidx.enabled(paths)  # goal_only: off-goal pages are not indexed
    for h in store.hosts(paths):
        with store.connect(paths, h, create=False) as con:
            c = store.counts(con)
            offgoal = gidx.count(con) if strict else 0
            # Progress = pages handled / (handled + still waiting in the queue).
            # A failed page put back in the queue counts as waiting, not handled.
            done = con.execute(
                "SELECT COUNT(*) FROM pages WHERE url NOT IN (SELECT url FROM queue)"
            ).fetchone()[0]
            tried = sum(c["pages"].values())
            known = done + c["queued"]
            # failures by cause; duplicates, robots.txt refusals and skipped
            # pages are outcomes, not failures (they never come back)
            causes = {s: n for s, n in c["pages"].items() if s not in NOT_FAILED and n}
            since = (clock.today() - dt.timedelta(days=7)).isoformat()
            healed = con.execute(
                "SELECT COUNT(*) FROM pages WHERE via='retry' AND status='ok' "
                "AND fetched>=?",
                (since,),
            ).fetchone()[0]
            retrying = con.execute(
                "SELECT COUNT(*) FROM queue WHERE via='retry'"
            ).fetchone()[0]
            # a good page queued for its weekly re-read (siteindex_refresh) is
            # handled already: it must not lower the progress bar every week
            refreshing = con.execute(
                "SELECT COUNT(*) FROM queue WHERE via='refresh'"
            ).fetchone()[0]
            done += refreshing
            gave = refused(con)
            out.append(
                {
                    "host": h,
                    "ok": c["pages"].get("ok", 0),
                    # read pages that fit no goal: kept out of the index
                    "offgoal": offgoal,
                    "indexed": c["pages"].get("ok", 0) - offgoal,
                    "queued": c["queued"],
                    "signin": c["pages"].get("signin", 0),
                    "gone": c["pages"].get("gone", 0),
                    "nodes": sum(c["nodes"].values()),
                    "edges": c["edges"],
                    "signed": c["signed"],
                    "kinds": c["kinds"],
                    "last": (store.get_meta(con, "last_run") or {}).get("day", ""),
                    "tried": tried,
                    "failed": sum(causes.values()),
                    "causes": causes,
                    # failures workgraph can still fix, and those the site
                    # refuses after every fix ("failed" stays the sum of both)
                    "fixable": sum(causes.values()) - sum(gave.values()),
                    "refused": sum(gave.values()),
                    "refused_causes": gave,
                    "outcomes": {
                        s: c["pages"][s] for s in OUTCOMES if c["pages"].get(s)
                    },
                    "healed": healed,
                    "retrying": retrying,
                    "refreshing": refreshing,
                    "refreshed": str(
                        (store.get_meta(con, "refresh") or {}).get("last") or ""
                    ),
                    "progress": round(done / known, 3) if known else 1.0,
                    # the two counts behind progress, so groups add up exactly
                    "done": done,
                    "known": known,
                }
            )
    out.sort(key=lambda r: -r["ok"])
    return out
