# SPDX-License-Identifier: Apache-2.0
"""Why a page was indexed, skipped or is still waiting (ADR-0077 §39).

For one URL: its stored status and best scores, each goal's score with the
reasons, how it was listed (link text, source, estimate), whether it is in
the queue, its URL section's yield and saturation, and, for a URL never
listed, what the scorer would say about it now.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_inventory as inv
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_coverage import db_host
from workgraph.agents.study.siteindex_extract import norm_url
from workgraph.agents.study.siteindex_goal import Goal


def _row(con: sqlite3.Connection, sql: str, *args: Any) -> dict[str, Any] | None:
    r = con.execute(sql, args).fetchone()
    return dict(r) if r is not None else None


def verdict(out: dict[str, Any]) -> str:
    p, i = out.get("page"), out.get("listed")
    if p and p["status"] == "ok":
        if (p.get("content") or 0) >= score.RELEVANT:
            return "indexed: relevant to the goal"
        if (p.get("hub") or 0) >= score.RELEVANT:
            return "indexed: leads to goal pages (hub)"
        return (
            "indexed, but relevant to no goal now (dormant)"
            if p.get("dormant")
            else "indexed"
        )
    if p:
        extra = f" (same as {p['canon']})" if p.get("canon") else ""
        return f"not kept: {p['status']}{extra}"
    if out.get("queued"):
        return "waiting in the queue"
    if out.get("section", {}).get("saturated"):
        return "skipped: its section stopped giving goal pages"
    if i:
        return (
            "listed only: scored below the fetch threshold"
            if i["est"] < score.QUEUE_MIN
            else "listed; will be read"
        )
    return "never seen by the crawl"


def why(paths: HubPaths, url: str, goals: list[Goal]) -> dict[str, Any]:
    u = norm_url(url)
    host = db_host(paths, u)
    out: dict[str, Any] = {"url": u, "host": host}
    if not host:
        s = score.link(goals, u)
        out |= {"verdict": "no index for this site yet", "now": s.as_dict()}
        return out
    with store.connect(paths, host, create=False) as con:
        p = _row(
            con,
            "SELECT url, title, kind, tier, status, fetched, content, hub, "
            "dormant, canon, interval, area, bookmarked, via FROM pages WHERE url=?",
            u,
        )
        out["page"] = p
        out["goals"] = [
            {**dict(r), "why": json.loads(r["why"] or "[]")}
            for r in con.execute(
                "SELECT goal, content, hub, why FROM page_goal WHERE url=? "
                "ORDER BY content DESC",
                (u,),
            )
        ]
        out["listed"] = _row(
            con, "SELECT anchor, source, est, depth FROM inventory WHERE url=?", u
        )
        out["queued"] = _row(con, "SELECT prio, depth, via FROM queue WHERE url=?", u)
        out["section"] = (
            _row(con, "SELECT * FROM sections WHERE area=?", inv.area_of(u)) or {}
        )
        if not out["goals"] and goals:
            anchor = (out["listed"] or {}).get("anchor", "")
            out["now"] = score.link(goals, u, anchor).as_dict()
    out["verdict"] = verdict(out)
    return out
