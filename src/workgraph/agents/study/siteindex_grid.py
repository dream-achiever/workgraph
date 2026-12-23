# SPDX-License-Identifier: Apache-2.0
"""The coverage grid: goal topic x page role x level, against targets (§39.4).

For every goal (a goal tree's track or a plain goal) and each of its topics:
the relevant pages your indexed websites hold, counted by page *role*
(``siteindex_presets.ROLES``: learn, read, practice, recall, video) and
level (foundation / intermediate / expert), against the goal's ``targets``
("consistent hashing: learn 1/1, read 0/1, practice 1/2"). A topic is
*complete* when every target is met; a goal's completeness is the share of
its target slots filled. ``gaps`` (1 - completeness, x goal weight) tell the
crawl planner where to spend the next runs.

A page counts for a topic when the topic's words are in its title or
headings (as ``siteindex_coverage``), it is relevant to the goal, it is not
the same article kept on another site (``xcanon``) and not a thin page.
It must also *cover* the topic (``siteindex_depth``): a list of questions
or a blog archive page that only names it is a ``mention``, shown but never
counted. A worked solution about its topic (requirements, API, data model,
high-level design...) counts as something to read as well as to practise.
Each site's index is read once (one query per site), so the grid stays fast
with hundreds of sites. ``save`` keeps dated snapshots for the weekly report.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import sqlite3
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_depth as depthmod
from workgraph.agents.study import siteindex_pool as poolmod
from workgraph.agents.study import siteindex_presets as presets
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_goal import W_LEARNED, Goal
from workgraph.state import write_text_atomic

THIN = 0.2
SNAPSHOTS = 60  # dated grids kept in grid.json
LEVELS = ("foundation", "intermediate", "expert")


def _topics(g: Goal) -> list[dict[str, Any]]:
    """The goal's own topics (not words learned from marks)."""
    return [t for t in g.topics if float(t["w"]) > W_LEARNED + 0.01]


def _rows(con: sqlite3.Connection) -> list[sqlite3.Row]:
    try:
        return con.execute(
            "SELECT p.url, p.title, p.headings, p.kind, p.tier, p.quality, "
            "g.goal, g.content FROM page_goal g JOIN pages p ON p.url=g.url "
            "WHERE p.status='ok' AND g.content>=? AND COALESCE(p.xcanon,'')=''",
            (score.RELEVANT,),
        ).fetchall()
    except sqlite3.Error:
        return []


def _heads(r: sqlite3.Row) -> list[str]:
    try:
        heads = json.loads(r["headings"] or "[]")[:40]
    except ValueError:
        heads = []
    return [str(h) for h in heads if str(h).strip()]


def _site_pages(paths: HubPaths, host: str, goals: list[Goal]) -> list[Any]:
    """``[goal, topic, page]`` for one site's relevant pages, mentions too."""
    by = {g.name: g for g in goals}
    out: list[Any] = []
    with store.connect(paths, host, create=False) as con:
        rows = _rows(con)
    for r in rows:
        g = by.get(r["goal"])
        q = r["quality"]
        if g is None or (q is not None and 0 <= q < THIN):
            continue
        heads, kind = _heads(r), r["kind"] or "page"
        title = str(r["title"] or "")
        role = presets.ROLE_OF.get(kind, "read")
        worked = None  # solves() once per page, only when needed
        for t in _topics(g):
            d = depthmod.depth(tuple(t["stems"]), r["url"], title, heads, kind, topic=t)
            if not d:
                continue
            roles = [role]
            if d == depthmod.FOCUS and role != "read":
                if worked is None:
                    worked = depthmod.solves(heads)
                if worked:
                    roles.append("read")
            page = {
                "url": r["url"],
                "title": r["title"] or r["url"],
                "site": host,
                "kind": kind,
                "role": role,
                "roles": roles,
                "depth": d,
                "level": r["tier"] or "intermediate",
                "score": round(float(r["content"]), 2),
            }
            out.append([g.name, t["label"], page])
    return out


def pages_by_topic(
    paths: HubPaths,
    goals: list[Goal],
    host: str = "",
    mentions: bool = False,
    cached: bool = False,
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """(goal, topic) -> the relevant pages about it, best first (thin pages
    and copies of an article kept on another site left out). A topic's
    words must be together in the title or in one heading. Pages that only
    mention the topic (``siteindex_depth``) are left out unless
    ``mentions``; each page has ``depth``, and ``roles`` (its kind's role,
    plus ``read`` for a worked solution about the topic). ``cached``: a site
    whose index did not change gives its kept rows (``siteindex_plan_cache``)."""
    from workgraph.agents.study import siteindex_plan_cache as plan_cache

    key = plan_cache.goals_key(goals) if cached else ""
    found: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for h in [h for h in store.hosts(paths) if host.lower() in h]:
        try:
            rows = plan_cache.rows(
                paths, h, "grid", key, functools.partial(_site_pages, paths, h, goals)
            )
        except (OSError, sqlite3.Error):
            continue
        for goal, topic, page in rows:
            if page["depth"] != depthmod.MENTION or mentions:
                found.setdefault((goal, topic), []).append(page)
    rank = {depthmod.FOCUS: 0, depthmod.SECTION: 1, depthmod.MENTION: 2}
    for v in found.values():
        v.sort(key=lambda p: (rank[p["depth"]], -p["score"], p["url"]))
    return found


def build(paths: HubPaths, goals: list[Goal], host: str = "") -> dict[str, Any]:
    """The grid for ``goals`` over every index (or hosts containing ``host``)."""
    cells: dict[tuple[str, str], dict[str, Any]] = {}
    for key, pages in pages_by_topic(
        paths, goals, host, mentions=True, cached=True
    ).items():
        c = cells.setdefault(
            key,
            {"roles": {}, "levels": {}, "best": None, "sites": set(), "mentions": 0},
        )
        for p in pages:
            if p["depth"] not in depthmod.COUNTS:
                c["mentions"] += 1
                continue
            c["best"] = c["best"] or p
            for role in p["roles"]:
                c["roles"][role] = c["roles"].get(role, 0) + 1
            if "practice" in p["roles"]:
                c.setdefault("practice_urls", set()).add(p["url"])
            c["levels"][p["level"]] = c["levels"].get(p["level"], 0) + 1
            c["sites"].add(p["site"])
    out: dict[str, Any] = {"goals": []}
    for g in goals:
        topics, filled, slots = [], 0, 0
        pool = poolmod.shared(paths, g, cells)  # problems + katas practise all
        for t in _topics(g):
            c = cells.get((g.name, t["label"])) or {
                "roles": {},
                "levels": {},
                "best": None,
                "sites": set(),
                "mentions": 0,
            }
            missing, pooled = {}, 0
            for role, need in g.targets.items():
                have = int(c["roles"].get(role, 0))
                if role == "practice" and have < need and pool["n"] > have:
                    pooled, have = pool["n"] - have, pool["n"]
                slots += need
                filled += min(have, need)
                if have < need:
                    missing[role] = need - have
            if g.level and not c["levels"].get(g.level) and c["roles"]:
                missing["level " + g.level] = 1
            topics.append(
                {
                    "topic": t["label"],
                    "roles": c["roles"],
                    "levels": c["levels"],
                    "missing": missing,
                    "complete": not missing,
                    "sites": len(c["sites"]),
                    "mentions": c["mentions"],
                    "best": c["best"],
                    "pooled": pooled,
                }
            )
        done = filled / slots if slots else 1.0
        out["goals"].append(
            {
                "goal": g.name,
                "plan": g.plan,
                "weight": g.weight,
                "targets": g.targets,
                "completeness": round(done, 3),
                "complete_topics": sum(1 for x in topics if x["complete"]),
                "of": len(topics),
                "gap": round((1 - done) * g.weight, 3),
                "topics": topics,
                "practice_from": pool["from"],
                "next_kata": pool["next"],
            }
        )
    out["goals"].sort(key=lambda x: -x["gap"])
    return out


def gaps(grid: dict[str, Any]) -> dict[str, float]:
    """Goal name -> its weighted gap (0 nothing missing .. 1)."""
    return {g["goal"]: float(g["gap"]) for g in grid.get("goals") or []}


def missing_topics(grid: dict[str, Any], goal: str) -> list[dict[str, Any]]:
    for g in grid.get("goals") or []:
        if g["goal"] == goal:
            return [t for t in g["topics"] if not t["complete"]]
    return []


def path(paths: HubPaths) -> Path:
    return store.root(paths) / "grid.json"


def history(paths: HubPaths) -> list[dict[str, Any]]:
    try:
        data = json.loads(path(paths).read_text())
    except (OSError, ValueError):
        return []
    return list(data.get("snapshots") or []) if isinstance(data, dict) else []


def save(paths: HubPaths, grid: dict[str, Any], day: dt.date | None = None) -> None:
    """Keep today's summary (per goal: completeness, complete topics)."""
    day_s = (day or clock.today()).isoformat()
    snap = {
        "day": day_s,
        "goals": {
            g["goal"]: {
                "completeness": g["completeness"],
                "complete_topics": g["complete_topics"],
                "of": g["of"],
                "gap": g["gap"],
            }
            for g in grid.get("goals") or []
        },
    }
    snaps = [s for s in history(paths) if s.get("day") != day_s] + [snap]
    p = path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps({"snapshots": snaps[-SNAPSHOTS:]}, indent=1))
