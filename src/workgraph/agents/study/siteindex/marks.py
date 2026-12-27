# SPDX-License-Identifier: Apache-2.0
"""Your marks on single pages, applied to just those pages (ADR-0115).

``study site mark URL useful`` pins one page in or out. Marks used to be part
of the goal's version, so one mark made the stored score of every page on
every site out of date (30,000 pages, hours of scoring). They are now kept
apart: each index remembers the marks its scores hold (meta ``goal_marks``),
and only a page whose mark is not the remembered one is scored again:

- at once by ``site mark`` and ``site audit`` (:func:`now`);
- else, when the index was busy, by the hourly repair (:func:`rule`) or the
  site's next crawl (``Frontier.start``).

A mark by hand whose title teaches the goal a new topic still changes the
version (``goal.Goal.learn``): every page is then scored again.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import TYPE_CHECKING, Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import goal as goalmod
from workgraph.agents.study.siteindex import store

if TYPE_CHECKING:
    from workgraph.agents.study.siteindex.repair import Rule

META = "goal_marks"
WAIT_S = 2.0  # a busy index: the hourly repair applies the mark
WHAT = "pages you marked since they were scored: only those scored again"
_PINNED = "('bookmark','home')"  # queue rows a score never drops (frontier)


def pins(goals: list[goalmod.Goal]) -> dict[str, list[str]]:
    """url -> the goals it is marked for, "+name" useful, "-name" not."""
    out: dict[str, set[str]] = {}
    for g in goals:
        for sign, urls in (("+", g.useful), ("-", g.not_useful)):
            for u in urls:
                out.setdefault(u, set()).add(sign + g.name)
    return {u: sorted(v) for u, v in out.items()}


def _here(con: sqlite3.Connection, url: str) -> bool:
    return (
        con.execute(
            "SELECT 1 FROM pages WHERE url=? AND status='ok' "
            "UNION ALL SELECT 1 FROM inventory WHERE url=?",
            (url, url),
        ).fetchone()
        is not None
    )


def _stored(con: sqlite3.Connection) -> dict[str, Any]:
    got = store.get_meta(con, META)
    return got if isinstance(got, dict) else {}


def due(con: sqlite3.Connection, goals: list[goalmod.Goal]) -> list[str]:
    """Pages and links of this index whose score does not hold their mark
    (new, changed or cleared)."""
    had, want = _stored(con), pins(goals)
    return [
        u
        for u in sorted({*had, *want})
        if had.get(u) != want.get(u) and (u in had or _here(con, u))
    ]


def remember(con: sqlite3.Connection, goals: list[goalmod.Goal]) -> None:
    """The scores of this index hold every current mark."""
    store.set_meta(con, META, {u: v for u, v in pins(goals).items() if _here(con, u)})


def apply(
    con: sqlite3.Connection, goals: list[goalmod.Goal], sem: Any, strict: bool
) -> list[str]:
    """Score the :func:`due` pages again and nothing else; ``strict``
    (``goal_only``): they leave or join the index with their score."""
    from workgraph.agents.study.siteindex import goal_flow
    from workgraph.agents.study.siteindex import goal_index as gidx

    urls = due(con, goals)
    if not urls:
        return []
    ver = goalmod.version(goals)
    with goal_flow.track(con):
        for u in urls:
            _score(con, goals, ver, sem, u)
            if strict:
                gidx.sync(con, u)
    remember(con, goals)
    return urls


def _score(
    con: sqlite3.Connection, goals: list[goalmod.Goal], ver: str, sem: Any, url: str
) -> None:
    from workgraph.agents.study.siteindex import frontier, publisher, score

    page = store.page(con, url)
    if page is not None and page["status"] == "ok":
        row = frontier._row(con, url)
        frontier.save_scores(con, url, frontier._scores(con, goals, row, sem), ver)
    r = con.execute(
        "SELECT anchor, parent, child, nxt, depth, area FROM inventory WHERE url=?",
        (url,),
    ).fetchone()
    if r is None:
        return
    est = score.link(goals, url, r[0], r[1], bool(r[2]), bool(r[3])).best
    con.execute("UPDATE inventory SET est=? WHERE url=?", (est, url))
    if est < score.QUEUE_MIN:
        con.execute(f"DELETE FROM queue WHERE url=? AND via NOT IN {_PINNED}", (url,))
    elif page is None:
        prio = est + publisher.bonus(url)
        store.enqueue(con, url, r[4], prio, "inventory", r[0], r[5])
        con.execute(
            f"UPDATE queue SET prio=? WHERE url=? AND via NOT IN {_PINNED}",
            (prio, url),
        )


def now(paths: HubPaths, cfg: Any, url: str) -> bool:
    """Apply the mark just made on ``url``; False when it has to wait (index
    busy) or there is nothing to score (no index, never scored for a goal)."""
    from workgraph.agents.study.siteindex import goal_index as gidx
    from workgraph.agents.study.siteindex import pageaudit
    from workgraph.agents.study.siteindex.coverage import db_host

    goals, _ver, sem = pageaudit._context(paths, cfg)
    host = db_host(paths, url)
    if not goals or not host:
        return False
    try:
        with store.connect(paths, host, create=False, timeout_s=WAIT_S) as con:
            if not store.get_meta(con, "goal_ver"):
                return False
            return url in apply(con, goals, sem, gidx.enabled(paths, cfg))
    except sqlite3.OperationalError:  # locked by a crawl: the repair does it
        return False


def rule(paths: HubPaths) -> Rule | None:
    """The hourly repair's rule for marks not applied yet; None without
    goals. A site never scored, or scored for an older goal, is left to its
    crawl and to the ``old_goal`` rule, which apply every mark."""
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.siteindex import goal_index as gidx
    from workgraph.agents.study.siteindex import pageaudit, repair

    cfg = cfgmod.load(paths)
    goals, ver, sem = pageaudit._context(paths, cfg)
    if not goals:
        return None

    def count(con: sqlite3.Connection, _ver: str) -> int:
        return len(due(con, goals)) if store.get_meta(con, "goal_ver") == ver else 0

    def fix(con: sqlite3.Connection, _today: dt.date) -> list[str]:
        return apply(con, goals, sem, gidx.enabled(paths, cfg))

    return repair.Rule("page_mark", WHAT, count, fix)
