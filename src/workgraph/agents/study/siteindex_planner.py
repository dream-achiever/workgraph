# SPDX-License-Identifier: Apache-2.0
"""Where the next crawl runs spend their time: on your biggest gaps (§39.4).

Each scheduled run reads only a few sites. Without goals they come in
bookmark order (``siteindex_crawl.candidates``). With goals, ``order`` puts
first the sites most likely to fill the coverage grid's gaps
(``siteindex_grid``): per goal, its weighted gap x how often the site gave
relevant pages for it x how many relevant-looking URLs it still has unread.
A site never read yet gets a fixed share of the largest gap, so new
sources are tried too; the bookmark order breaks ties. ``boosts`` lets a
site's frontier read pages of a goal with a large gap first.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store

NEW_SITE = 0.5  # share of the largest gap a never-read site is worth
UNREAD_CAP = 25


def _site_value(con: sqlite3.Connection, gaps: dict[str, float]) -> float:
    ok = con.execute("SELECT COUNT(*) FROM pages WHERE status='ok'").fetchone()[0]
    rel = dict(
        con.execute(
            "SELECT goal, COUNT(*) FROM page_goal WHERE content>=? GROUP BY goal",
            (score.RELEVANT,),
        ).fetchall()
    )
    unread = con.execute(
        "SELECT COUNT(*) FROM inventory WHERE est>=? "
        "AND url NOT IN (SELECT url FROM pages)",
        (score.RELEVANT,),
    ).fetchone()[0]
    queued = con.execute("SELECT COUNT(*) FROM queue").fetchone()[0]
    left = min(UNREAD_CAP, unread + (1 if queued else 0)) / UNREAD_CAP
    return float(
        sum(
            gap * (rel.get(g, 0) + 1) / (ok + 2) * (0.2 + 0.8 * left)
            for g, gap in gaps.items()
        )
    )


def order(
    paths: HubPaths, sites: list[dict[str, Any]], gaps: dict[str, float]
) -> list[dict[str, Any]]:
    """``sites`` best first for ``gaps`` (goal -> weighted gap); each site
    gets ``plan_value``. No gaps: the order is unchanged."""
    if not gaps or not any(gaps.values()):
        return sites
    have = set(store.hosts(paths))
    top = max(gaps.values())
    for i, s in enumerate(sites):
        v = NEW_SITE * top
        if store.folder(paths, s["host"]).name in have:
            try:
                with store.connect(paths, s["host"], create=False) as con:
                    v = _site_value(con, gaps)
            except (OSError, sqlite3.Error):
                pass
        s["plan_value"] = round(v, 4)
        s["_rank"] = i
    out = sorted(sites, key=lambda s: (-s["plan_value"], s["_rank"]))
    for s in out:
        s.pop("_rank", None)
    return out


def boosts(gaps: dict[str, float]) -> dict[str, float]:
    """Goal -> priority factor 0.6 (nothing missing) .. 1.4 (all missing)."""
    return {g: round(0.6 + 0.8 * max(0.0, min(1.0, v)), 3) for g, v in gaps.items()}
