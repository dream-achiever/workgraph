# SPDX-License-Identifier: Apache-2.0
"""One definition per count of the website index (Phase 0, 2026-12-26).

``site status``, the site doctor, the brief, the blog groups and the health
checks all count through this module, so each number means one thing. The
names are the ones in ``docs/architecture/GLOSSARY.md`` (website index).

Per site (one ``graph.db``), every function takes the open connection:

- :func:`known`, :func:`handled`, :func:`waiting`, :func:`waiting_reread`
  (crawl progress, :func:`crawl_pct`);
- :func:`indexed`, :func:`offgoal_dormant`, :func:`failed_fixable`,
  :func:`refused`, :func:`outcomes` (where the read pages ended);
- :func:`goal_indexed`, :func:`goal_unread` (goal completeness,
  :func:`goal_pct`).

:func:`row` gives them all for one site; :func:`totals` adds rows up the one
way every report shows them. Old dict keys (``queued``, ``done``,
``progress``, ``ok``) stay in ``query.status`` rows as aliases.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from workgraph.agents.study.siteindex import lifecycle

REREAD_VIA = "refresh"  # refresh.VIA: an indexed page queued for its weekly re-read
# status row keys the site doctor keeps in its daily snapshot for totals()
SNAPSHOT_KEYS = (
    "indexed",
    "offgoal_dormant",
    "known",
    "handled",
    "waiting",
    "waiting_reread",
    "goal_indexed",
    "goal_unread",
)


def _one(con: sqlite3.Connection, sql: str, args: tuple[Any, ...] = ()) -> int:
    return int(con.execute(sql, args).fetchone()[0] or 0)


def _stored_not_queued(con: sqlite3.Connection) -> int:
    return _one(
        con, "SELECT COUNT(*) FROM pages WHERE url NOT IN (SELECT url FROM queue)"
    )


def queued(con: sqlite3.Connection) -> int:
    """Every queue row: waiting plus waiting_reread (the old ``queued``)."""
    return _one(con, "SELECT COUNT(*) FROM queue")


def waiting(con: sqlite3.Connection) -> int:
    """Addresses waiting in the queue for a first read or a retry (not a re-read)."""
    return _one(
        con, "SELECT COUNT(*) FROM queue WHERE coalesce(via, '') != ?", (REREAD_VIA,)
    )


def waiting_reread(con: sqlite3.Connection) -> int:
    """Indexed pages queued for their weekly re-read (handled already)."""
    return _one(con, "SELECT COUNT(*) FROM queue WHERE via = ?", (REREAD_VIA,))


def known(con: sqlite3.Connection) -> int:
    """Addresses a site knows: stored pages not queued plus every queue row."""
    return _stored_not_queued(con) + queued(con)


def handled(con: sqlite3.Connection) -> int:
    """Known addresses not waiting: pages with an end state, re-reads included."""
    return _stored_not_queued(con) + waiting_reread(con)


def offgoal_dormant(con: sqlite3.Connection, strict: bool) -> int:
    """Read ``ok`` pages kept out of the index for the goal (goal_only, else 0)."""
    if not strict:
        return 0
    from workgraph.agents.study.siteindex import goal_index as gidx

    return int(gidx.count(con))


def indexed(con: sqlite3.Connection, strict: bool) -> int:
    """Pages in the index: status ``ok`` minus :func:`offgoal_dormant`."""
    ok = _one(con, "SELECT COUNT(*) FROM pages WHERE status = 'ok'")
    return ok - offgoal_dormant(con, strict)


def outcomes(con: sqlite3.Connection) -> dict[str, int]:
    """Stored pages by status (every terminal outcome kind, ``ok`` included)."""
    return {
        str(s): int(n)
        for s, n in con.execute("SELECT status, COUNT(*) FROM pages GROUP BY status")
    }


def outcomes_by_end(con: sqlite3.Connection) -> dict[str, int]:
    """Stored pages by lifecycle end (``lifecycle.OUTCOMES``: indexed, short, ...)."""
    out: dict[str, int] = {}
    for s, n in outcomes(con).items():
        end = lifecycle.OUTCOME.get(s, "unknown")
        out[end] = out.get(end, 0) + n
    return out


def failures(con: sqlite3.Connection) -> dict[str, int]:
    """Stored pages that failed, by status (duplicates, robots ... are not)."""
    from workgraph.agents.study.siteindex import query

    return {s: n for s, n in outcomes(con).items() if s not in query.NOT_FAILED and n}


def refused(con: sqlite3.Connection) -> dict[str, int]:
    """Failed pages the site refuses after every fix workgraph has, by cause."""
    from workgraph.agents.study.siteindex import query

    return dict(query.refused(con))


def failed_fixable(con: sqlite3.Connection) -> int:
    """Failed pages workgraph can still fix: :func:`failures` minus :func:`refused`."""
    return sum(failures(con).values()) - sum(refused(con).values())


def goal_indexed(con: sqlite3.Connection) -> int:
    """Goal pages in the index: ``ok``, not a canonical copy, content >= RELEVANT."""
    from workgraph.agents.study.siteindex import pageaudit

    return int(pageaudit.goal_count(con))


def goal_unread(con: sqlite3.Connection) -> int:
    """Queued addresses predicted to fit the goal (prio >= RELEVANT), not ``ok``."""
    from workgraph.agents.study.siteindex import pageaudit

    return int(pageaudit.unread_goal(con))


def goal_pct(goal_in: int, goal_left: int) -> float:
    """Share of known goal pages indexed, 0-100 (one decimal; 100 only when
    none is left: 9999 of 10000 is 99.9, as :func:`crawl_pct` does)."""
    total = goal_in + goal_left
    if not total:
        return 100.0
    share = round(100.0 * goal_in / total, 1)
    return min(share, 99.9) if goal_left else 100.0


def pct_text(pct: float) -> str:
    """A 0-100 share as a whole percent for a column or a line: "100%" only
    for 100 itself (99.6 shows "99%", never "100%" with pages left)."""
    p = float(pct)
    return "100%" if p >= 100.0 else f"{min(round(p), 99)}%"


def crawl_pct(done: int, all_known: int, left: int) -> float:
    """Crawl progress 0-1: handled / known; 1.0 only when nothing is waiting."""
    if not all_known:
        return 1.0
    share = round(done / all_known, 3)
    return min(share, 0.999) if left else 1.0


def row(con: sqlite3.Connection, strict: bool) -> dict[str, Any]:
    """Every count of one site, under its glossary name."""
    rest = _stored_not_queued(con)
    q_all, reread = queued(con), waiting_reread(con)
    wait = q_all - reread
    k, h = rest + q_all, rest + reread
    off = offgoal_dormant(con, strict)
    by = outcomes(con)
    from workgraph.agents.study.siteindex import query

    fails = {s: n for s, n in by.items() if s not in query.NOT_FAILED and n}
    gave = refused(con)
    g_in, g_left = goal_indexed(con), goal_unread(con)
    return {
        "known": k,
        "handled": h,
        "waiting": wait,
        "waiting_reread": reread,
        "indexed": by.get("ok", 0) - off,
        "offgoal_dormant": off,
        "failed_fixable": sum(fails.values()) - sum(gave.values()),
        "refused": sum(gave.values()),
        "outcomes": by,
        "failures": fails,  # :func:`failures` by status (row reads pages once)
        "refused_causes": gave,  # :func:`refused` by cause
        "goal_indexed": g_in,
        "goal_unread": g_left,
        "goal_pct": goal_pct(g_in, g_left),
        "crawl_pct": crawl_pct(h, k, wait),
    }


def _int(r: dict[str, Any], *keys: str) -> int:
    for k in keys:
        if r.get(k) is not None:
            try:
                return int(r[k])
            except (TypeError, ValueError):
                return 0
    return 0


def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Status rows added up: the one set of totals status, doctor, brief and
    health show. Old rows (doctor snapshots before 2026-12-26) fall back to
    their old keys (``ok``, ``queued``, ``done``, ``fixable``)."""
    t: dict[str, Any] = {
        "sites": len(rows),
        "indexed": sum(_int(r, "indexed", "ok") for r in rows),
        "offgoal_dormant": sum(_int(r, "offgoal_dormant", "offgoal") for r in rows),
        "known": sum(_int(r, "known") for r in rows),
        "handled": sum(_int(r, "handled", "done") for r in rows),
        "waiting": sum(_int(r, "waiting", "queued") for r in rows),
        "waiting_reread": sum(_int(r, "waiting_reread", "refreshing") for r in rows),
        "failed_fixable": sum(_int(r, "fixable", "failed") for r in rows),
        "refused": sum(_int(r, "refused") for r in rows),
        "goal_indexed": sum(_int(r, "goal_indexed") for r in rows),
        "goal_unread": sum(_int(r, "goal_unread") for r in rows),
    }
    t["crawl_pct"] = crawl_pct(t["handled"], t["known"], t["waiting"])
    t["goal_pct"] = goal_pct(t["goal_indexed"], t["goal_unread"])
    return t


def line(t: dict[str, Any]) -> str:
    """The one totals line (brief, health, doctor): same words everywhere."""
    return (
        f"{t['sites']} sites; {t['indexed']} pages indexed; "
        f"crawl {round(100 * float(t['crawl_pct']))}% "
        f"({t['waiting']} waiting, {t['waiting_reread']} waiting for a re-read); "
        f"goal {t['goal_pct']}% of known goal pages indexed "
        f"({t['goal_indexed']} indexed, {t['goal_unread']} not read yet)"
    )
