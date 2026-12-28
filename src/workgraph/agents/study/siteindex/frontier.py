# SPDX-License-Identifier: Apache-2.0
"""What a goal crawl reads next, and when it is finished (ADR-0077 §39).

``siteindex_crawl.crawl`` asks a ``Frontier`` (when the person has goals,
``siteindex_goal.active``) instead of its fixed word list:

- **priority** = the link's best score (content or hub) x the yield of its
  URL section (relevant pages found there so far), so a section that keeps
  giving goal pages is read first; bookmarks and the home page stay first;
- **list widely, fetch narrowly**: every URL seen is listed
  (``siteindex_inventory``); only those scoring ``QUEUE_MIN`` or more are
  queued; a relevant page's next lesson and its table-of-contents children
  inherit its relevance (series awareness);
- **saturation**: a section stops once its last ``SATURATE`` pages all
  missed the goal; **off-goal budget**: a site stops after
  ``off_budget`` pages that missed the goal (plus one per goal page read),
  however big it is;
- **revisit**: a relevant page is read again after ``REVISIT_RELEVANT`` days,
  others after ``REVISIT_OTHER``; an unchanged page doubles its interval (to
  ``REVISIT_MAX``), a changed one halves it;
- **goal change**: stored pages and listed URLs are scored again offline from
  the text already kept (no refetch), the queue is rebuilt, and pages
  relevant to no goal become ``dormant`` (kept, never deleted);
- **a short queue** (§39.8): a big sitemap once left 2,000+ URLs queued on a
  site with 23 pages read. Every queued URL is also listed in the inventory,
  so at each start the queue keeps only its best ``QUEUE_CAP`` rows (thin
  topics' links lifted first) and is refilled from the inventory as it
  drains; nothing listed is lost, bookmarks and the home page always stay.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections.abc import Callable
from typing import Any

from workgraph.agents.study.siteindex import (
    dedup,
    goal_flow,
    marks,
    previews,
    publisher,
    refresh,
    score,
    store,
)
from workgraph.agents.study.siteindex import goal as goalmod
from workgraph.agents.study.siteindex import inventory as inv
from workgraph.agents.study.siteindex import thin as thinmod
from workgraph.agents.study.siteindex.extract import Extract, norm_url

SATURATE = 15
OFF_BUDGET_MIN = 30
REVISIT_RELEVANT = 21
REVISIT_OTHER = 90
REVISIT_MAX = 180
REVISIT_MIN = 7
# read even in a saturated section: a retry is a page the goal already chose
FIRST = ("bookmark", "home", "retry", "refresh")  # never cut by a saturated section
QUEUE_CAP = 300  # queued URLs kept per site; the rest wait in the inventory
Log = Callable[[str], None]


def _row(con: sqlite3.Connection, url: str) -> dict[str, Any]:
    """A stored page as the scorer reads it (links from the graph)."""
    p = store.page(con, url)
    if p is None:
        return {}
    try:
        heads = json.loads(p["headings"] or "[]")
    except ValueError:
        heads = []
    kids = con.execute(
        "SELECT n.url, n.title, e.rel FROM edges e JOIN nodes n ON n.id=e.dst "
        "WHERE e.src=? AND e.rel IN ('contains','links') AND n.url!=''",
        (f"p:{url}",),
    ).fetchall()
    anchor = {
        r[0]: str(r[1] or "")
        for r in con.execute(
            "SELECT url, anchor FROM inventory WHERE url IN "
            "(SELECT n.url FROM edges e JOIN nodes n ON n.id=e.dst WHERE e.src=?)",
            (f"p:{url}",),
        )
    }
    q = p["quality"] if p["quality"] is not None else -1
    if q < 0:  # kept before quality was measured: judge it from its text
        from workgraph.agents.study.siteindex import quality as qual

        q = qual.from_text(p["text"] or "", heads, p["kind"] or "page")
        store.update_page(con, url, quality=q)
    return {
        "url": url,
        "title": p["title"] or "",
        "headings": heads,
        "text": p["text"] or "",
        "kind": p["kind"] or "page",
        "tier": p["tier"] or "",
        "quality": q,
        "published": p["published"] or "",
        "outline": [
            (r[0], r[1] or anchor.get(r[0], "")) for r in kids if r[2] == "contains"
        ],
        "links": [(r[0], anchor.get(r[0], "")) for r in kids if r[2] == "links"],
    }


def save_scores(
    con: sqlite3.Connection, url: str, scores: dict[str, score.Score], ver: str
) -> score.Score:
    con.execute("DELETE FROM page_goal WHERE url=?", (url,))
    for name, s in scores.items():
        con.execute(
            "INSERT INTO page_goal(url, goal, content, hub, why) "
            "VALUES (?, ?, ?, ?, ?)",
            (url, name, s.content, s.hub, json.dumps(s.why)),
        )
    b = score.best(scores)
    store.update_page(
        con,
        url,
        content=b.content,
        hub=b.hub,
        goal_ver=ver,
        area=inv.area_of(url),
        dormant=int(b.content < score.RELEVANT and b.hub < score.RELEVANT),
    )
    return b


def _scores(
    con: sqlite3.Connection, goals: list[goalmod.Goal], row: dict[str, Any], sem: Any
) -> dict[str, score.Score]:
    """Word scores, moved by the page's stored meaning vector when semantic
    scoring is on (``siteindex_semantic``)."""
    vec = None
    if sem is not None and row.get("url"):
        from workgraph.agents.study.siteindex import semantic

        vec = semantic.page_vec(con, row["url"], sem.model)
        if vec is not None:
            row = {**row, "meaning": sem.meanings(goals, vec)}
    scores = score.page(goals, row)
    if vec is not None:
        sem.adjust(goals, scores, vec)
        score.cap_listing(row, scores)
    previews.cap(con, row, scores)
    return scores


def rescore(
    con: sqlite3.Connection, goals: list[goalmod.Goal], sem: Any = None
) -> dict[str, int]:
    """Score every kept page and listed URL again for ``goals`` (offline).
    What it changes in the goal counts is kept apart (``goal_flow``)."""
    with goal_flow.track(con):
        return _rescore(con, goals, sem)


def _rescore(
    con: sqlite3.Connection, goals: list[goalmod.Goal], sem: Any
) -> dict[str, int]:
    ver = goalmod.version(goals)
    urls = [r[0] for r in con.execute("SELECT url FROM pages WHERE status='ok'")]
    relevant = 0
    for u in urls:
        b = save_scores(con, u, _scores(con, goals, _row(con, u), sem), ver)
        relevant += int(b.content >= score.RELEVANT)
    # links a classic crawl queued were never listed: list and score them now
    for r in con.execute(
        "SELECT url, depth, via, anchor FROM queue "
        "WHERE via NOT IN ('bookmark','home') "
        "AND url NOT IN (SELECT url FROM inventory)"
    ).fetchall():
        inv.add(con, goals, r[0], r[3] or "", r[2] or "link", r[1] or 0)
    listed = inv.rescore(con, goals)
    con.execute(  # the queue follows the new estimates; bookmarks always stay
        "DELETE FROM queue WHERE via NOT IN ('bookmark','home') AND url IN "
        "(SELECT url FROM inventory WHERE est<?)",
        (score.QUEUE_MIN,),
    )
    con.execute(  # queued URLs take the new goal's priority, not the old one
        "UPDATE queue SET prio=(SELECT est FROM inventory i WHERE i.url=queue.url) "
        "WHERE via NOT IN ('bookmark','home') AND url IN (SELECT url FROM inventory)"
    )
    for (u,) in con.execute(  # a company's post on a shared platform: first
        "SELECT url FROM queue WHERE via NOT IN ('bookmark','home')"
    ).fetchall():
        if extra := publisher.bonus(u):
            con.execute("UPDATE queue SET prio=prio+? WHERE url=?", (extra, u))
    # a new goal judges every section afresh, counted from what is kept
    con.execute("DELETE FROM sections")
    con.execute(
        "INSERT INTO sections(area, listed) SELECT area, COUNT(*) FROM inventory "
        "GROUP BY area"
    )
    con.execute(
        "INSERT INTO sections(area, fetched, relevant) "
        "SELECT area, COUNT(*), SUM(content>=?) FROM pages "
        "WHERE status='ok' AND area!='' GROUP BY area "
        "ON CONFLICT(area) DO UPDATE SET fetched=excluded.fetched, "
        "relevant=excluded.relevant",
        (score.RELEVANT,),
    )
    for r in inv.unread(con):
        store.enqueue(
            con,
            r["url"],
            r["depth"],
            float(r["est"]) + publisher.bonus(r["url"]),
            "inventory",
            r["anchor"],
            r["area"],
        )
    store.set_meta(con, "goal_ver", ver)
    marks.remember(con, goals)
    return {"pages": len(urls), "relevant": relevant, "listed": listed}


def refill(
    con: sqlite3.Connection, thin: list[dict[str, Any]], cap: int = QUEUE_CAP
) -> int:
    """Queue the best listed, unread URLs (a thin topic's first) until the
    queue holds ``cap`` of them; how many were added. Re-reads (``refresh``)
    do not count: 300+ of them once kept every unread page of a site out of
    its queue (designgurus.io: 3,085 listed goal pages, 2026-12-23)."""
    have = int(
        con.execute(
            "SELECT COUNT(*) FROM queue WHERE via NOT IN ('bookmark','home','refresh')"
        ).fetchone()[0]
    )
    if have >= cap:
        return 0
    queued = {r[0] for r in con.execute("SELECT url FROM queue")}
    rows = [r for r in inv.unread(con) if r["url"] not in queued]
    for r in rows:
        r["want"] = (
            float(r["est"])
            + (thinmod.BONUS if thinmod.hit(thin, r["anchor"] or "", r["url"]) else 0.0)
            + publisher.bonus(r["url"])
        )
    rows.sort(key=lambda r: -r["want"])
    for r in rows[: cap - have]:
        store.enqueue(
            con, r["url"], r["depth"], r["want"], "inventory", r["anchor"], r["area"]
        )
    return min(len(rows), cap - have)


def trim(con: sqlite3.Connection, cap: int = QUEUE_CAP) -> int:
    """Drop queued URLs beyond the best ``cap``; only rows the inventory lists
    at ``QUEUE_MIN`` or more (``refill`` brings them back). Re-reads of kept
    pages (``refresh``) stay: ``refill`` lists unread pages only, so a dropped
    re-read was lost until the next week. Rows dropped."""
    cur = con.execute(
        "DELETE FROM queue WHERE via NOT IN ('bookmark','home','refresh') "
        "AND url IN (SELECT url FROM inventory WHERE est>=?) "
        "AND url NOT IN (SELECT url FROM queue "
        "WHERE via NOT IN ('bookmark','home','refresh') "
        "ORDER BY prio DESC, depth, url LIMIT ?)",
        (score.QUEUE_MIN, cap),
    )
    return int(cur.rowcount or 0)


def _excluded(s: score.Score) -> bool:
    """A link the rules turned down for what it is, not for its words."""
    return any(
        w.startswith(("account, legal", "marked not useful", "date archive", "listing"))
        for w in s.why
    )


class Frontier:
    def __init__(
        self,
        goals: list[goalmod.Goal],
        in_scope: Callable[[str], bool],
        off_budget: int = OFF_BUDGET_MIN,
        max_depth: int = 5,
        goal_unlimited: bool = False,
        boost: dict[str, float] | None = None,
        sem: Any = None,
        take_all: bool = False,
        thin: list[dict[str, Any]] | None = None,
    ) -> None:
        self.goals = goals
        # every in-scope page is wanted: a section you picked page by page,
        # or a seed-pack site (the off-goal budget still stops it)
        self.take_all = take_all
        # goal -> priority factor from the coverage grid's gaps
        # (siteindex_planner.boosts); semantic scorer (siteindex_semantic)
        self.boost = dict(boost or {})
        self.sem = sem
        # topics under their target: their links go first (siteindex_thin)
        self.thin = list(thin or [])
        self.ver = goalmod.version(goals)
        self.in_scope = in_scope
        self.off_budget = max(OFF_BUDGET_MIN, off_budget)
        self.max_depth = max_depth
        # no depth limit for goal links: deeper pages list their links, and a
        # link past max_depth is queued when it scores as a goal page
        self.goal_unlimited = goal_unlimited
        self.border: list[str] = []  # pages a model may judge (score_model)
        self.got = {
            "relevant": 0,
            "off_goal": 0,
            "saturated": 0,
            "listed": 0,
            "duplicate": 0,
            "unchanged": 0,
        }

    # -- start and seeds
    def start(self, con: sqlite3.Connection, log: Log) -> None:
        if store.get_meta(con, "goal_ver") != self.ver:
            got = rescore(con, self.goals, self.sem)
            log(
                f"goal changed: scored {got['pages']} pages and {got['listed']} "
                f"listed URLs again ({got['relevant']} relevant)"
            )
        elif marked := marks.apply(con, self.goals, self.sem, False):  # crawl syncs
            log(f"{len(marked)} pages you marked: scored again")
        freed = dedup.release(con)
        if freed:
            log(f"{freed} pages marked duplicate by the old rule: checked again")
        if moved := refresh.settle_order(con):
            log(f"{moved} pages to read again wait behind the unread goal pages")
        with goal_flow.track(con, goal_flow.CAP):  # moves goal_unread, reads nothing
            refilled = refill(con, self.thin)
            lifted = thinmod.lift(con, self.thin)
            if lifted:
                log(f"{lifted} queued links name a topic under its target: read first")
            trimmed = trim(con)
        if refilled or trimmed:
            log(f"queue: {refilled} listed URLs back in, {trimmed} wait in the list")

    def _yield(self, con: sqlite3.Connection, area: str) -> float:
        r = con.execute(
            "SELECT fetched, relevant FROM sections WHERE area=?", (area,)
        ).fetchone()
        return (r[1] + 1) / (r[0] + 2) if r else 0.5

    def prio(
        self, con: sqlite3.Connection, s: score.Score, url: str, depth: int
    ) -> float:
        base = s.best * (0.6 + 0.4 * self._yield(con, inv.area_of(url)))
        return base * self.boost.get(s.goal, 1.0) - 0.02 * depth

    def offer(
        self,
        con: sqlite3.Connection,
        url: str,
        anchor: str,
        source: str,
        depth: int,
        parent: float = 0.0,
        child: bool = False,
        nxt: bool = False,
    ) -> bool:
        """List a URL; queue it when worth reading. True when queued."""
        if not self.in_scope(url) or store.page(con, url) is not None:
            return False
        s = inv.add(con, self.goals, url, anchor, source, depth, parent, child, nxt)
        self.got["listed"] += 1
        series = nxt and parent >= score.RELEVANT
        if self.take_all and s.best < score.QUEUE_MIN and not _excluded(s):
            s = score.Score(content=score.QUEUE_MIN, goal=s.goal, why=s.why)
        deep = depth > self.max_depth and not (
            self.goal_unlimited and s.best >= score.RELEVANT
        )
        if (s.best < score.QUEUE_MIN and not series) or deep:
            return False
        prio = self.prio(con, s, url, depth)
        if thinmod.hit(self.thin, anchor, url):
            prio += thinmod.BONUS
        prio += publisher.bonus(url)  # a product/AI company's post goes first
        store.enqueue(
            con,
            url,
            depth,
            prio,
            source,
            anchor,
            inv.area_of(url),
        )
        return True

    # -- the loop
    def admit(self, con: sqlite3.Connection, q: sqlite3.Row) -> str:
        if q["via"] in FIRST:
            return ""
        area = inv.area_of(q["url"])
        r = con.execute(
            "SELECT saturated FROM sections WHERE area=?", (area,)
        ).fetchone()
        if r and r[0]:
            self.got["saturated"] += 1
            return "saturated"
        return ""

    def fresh(
        self, con: sqlite3.Connection, url: str, today: dt.date, lastmod: str
    ) -> bool:
        old = store.page(con, url)
        if old is None or old["status"] != "ok" or not old["fetched"]:
            return False
        if lastmod and old["lastmod"] and lastmod[:10] > old["lastmod"][:10]:
            return False
        days = old["interval"] or (
            REVISIT_RELEVANT
            if (old["content"] or 0) >= score.RELEVANT
            else REVISIT_OTHER
        )
        try:
            age = (today - dt.date.fromisoformat(old["fetched"][:10])).days
        except ValueError:
            return False
        return age < days

    def revisit(
        self, con: sqlite3.Connection, url: str, changed: bool, relevant: bool
    ) -> None:
        old = store.page(con, url)
        base = REVISIT_RELEVANT if relevant else REVISIT_OTHER
        cur = (old["interval"] if old is not None else 0) or base
        new = max(REVISIT_MIN, cur // 2) if changed else min(REVISIT_MAX, cur * 2)
        store.update_page(con, url, interval=new)

    def read(self, con: sqlite3.Connection, q: sqlite3.Row, ex: Extract) -> score.Score:
        """Score a page just stored, update its section, list its links."""
        scores = _scores(
            con,
            self.goals,
            {**ex.as_page(), "outline": ex.outline, "links": ex.links},
            self.sem,
        )
        b = save_scores(con, ex.url, scores, self.ver)
        hit = b.content >= score.RELEVANT or b.hub >= score.RELEVANT
        if b.content >= score.RELEVANT:
            self.got["relevant"] += 1
        elif not hit:
            self.got["off_goal"] += 1
        if score.BORDER[0] <= b.content < score.BORDER[1]:
            self.border.append(ex.url)
        area = inv.area_of(ex.url)
        con.execute(
            "INSERT INTO sections(area, fetched, relevant, low_streak) "
            "VALUES (?, 1, ?, ?) "
            "ON CONFLICT(area) DO UPDATE SET fetched=fetched+1, "
            "relevant=relevant+excluded.relevant, "
            "low_streak=CASE WHEN excluded.low_streak=0 THEN 0 ELSE low_streak+1 END",
            (area, int(b.content >= score.RELEVANT), 0 if hit else 1),
        )
        con.execute(
            "UPDATE sections SET saturated=1 "
            "WHERE area=? AND low_streak>=? AND fetched>=?",
            (area, SATURATE, SATURATE),
        )
        if q["depth"] < self.max_depth or self.goal_unlimited:
            kids = {u for u, _ in ex.outline}
            for u, t in ex.links:
                self.offer(
                    con,
                    u,
                    t,
                    "link",
                    q["depth"] + 1,
                    b.content,
                    u in kids,
                    u == ex.next_url,
                )
            for u, t in ex.tags:  # a tag page: read only for a goal topic
                self.offer(con, u, t, "tag", q["depth"] + 1)
            if ex.next_url and ex.next_url not in dict(ex.links):
                self.offer(
                    con,
                    ex.next_url,
                    "next",
                    "link",
                    q["depth"] + 1,
                    b.content,
                    False,
                    True,
                )
        return b

    def feed(self, con: sqlite3.Connection, data: bytes, depth: int) -> int:
        """List a site feed's posts (titles as link text); count queued."""
        return sum(
            int(self.offer(con, norm_url(u), title, "feed", depth))
            for u, title in inv.from_feed(data)
        )

    def stop(self, con: sqlite3.Connection) -> str:
        """Stop the site once its off-goal pages pass the budget. Each goal
        page read earns one more: the count is for the site's life, so a
        fixed budget stopped developer.okta.com (34 off-goal, 76 goal pages,
        80 goal pages unread) before a single read in every run (2026-12-15)."""
        off, rel = con.execute(
            "SELECT COALESCE(SUM(content<? AND hub<?), 0), "
            "COALESCE(SUM(content>=?), 0) FROM pages WHERE status='ok'",
            (score.RELEVANT, score.RELEVANT, score.RELEVANT),
        ).fetchone()
        if off >= self.off_budget + rel:
            return f"off-goal budget {self.off_budget} reached"
        return ""

    def summary(self, con: sqlite3.Connection) -> dict[str, Any]:
        rel = con.execute(
            "SELECT COUNT(*) FROM pages WHERE status='ok' AND content>=?",
            (score.RELEVANT,),
        ).fetchone()[0]
        todo = len(inv.unread(con))
        sat = con.execute("SELECT COUNT(*) FROM sections WHERE saturated=1").fetchone()[
            0
        ]
        return {
            "relevant_pages": rel,
            "relevant_unread": todo,
            "saturated_sections": sat,
            "goal_ver": self.ver,
            **self.got,
        }


def for_run(paths: Any, cfg: Any, today: dt.date | None = None) -> list[goalmod.Goal]:
    """The goals of this run, from the study config (``site_goal_crawl``)."""
    return goalmod.active(
        paths,
        getattr(cfg, "site_goal_crawl", "auto"),
        list(getattr(cfg, "priority_roles", []) or getattr(cfg, "roles", [])),
        today,
    )
