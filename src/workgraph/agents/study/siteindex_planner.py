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

**Pages per site follow its yield** (§39.5): every site used to get the same
pages per run, so a site where nearly every page read was relevant (and a
thousand more were listed) moved as slowly as one where four in five pages
missed the goal. ``page_factor`` scales a run's pages for a site by its
smoothed share of relevant pages (``FACTOR_MIN`` .. ``FACTOR_MAX``); a site
read fewer than ``YIELD_MIN_PAGES`` times keeps the plain budget, and one
with nothing relevant left to read gets the least.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store

NEW_SITE = 0.5  # share of the largest gap a never-read site is worth
UNREAD_CAP = 25
FACTOR_MIN, FACTOR_MAX = 0.5, 2.5  # pages per run x this, by the site's yield
YIELD_MIN_PAGES = 5  # pages read before the yield is trusted


def page_factor(ok: int, relevant: int, left: bool) -> float:
    """Pages-per-run factor for a site: ``FACTOR_MIN`` when nothing relevant
    is left to read, 1 for a site barely read, else 0.5 + 2 x its smoothed
    relevant share (a site with every page relevant reads 2.5x)."""
    if not left:
        return FACTOR_MIN
    if ok < YIELD_MIN_PAGES:
        return 1.0
    y = (relevant + 1) / (ok + 2)
    return round(max(FACTOR_MIN, min(FACTOR_MAX, FACTOR_MIN + 2 * y)), 2)


def pages_for(site: dict[str, Any], pages: int) -> int:
    """This run's page budget for ``site`` (``order`` set ``page_factor``);
    0 pages (a run that only checks sign-in) stays 0."""
    if pages <= 0:
        return pages
    return max(1, round(pages * float(site.get("page_factor") or 1.0)))


def _site_value(con: sqlite3.Connection, gaps: dict[str, float]) -> tuple[float, float]:
    """(the site's value for the gaps, its pages-per-run factor)."""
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
    value = float(
        sum(
            gap * (rel.get(g, 0) + 1) / (ok + 2) * (0.2 + 0.8 * left)
            for g, gap in gaps.items()
        )
    )
    relevant = con.execute(
        "SELECT COUNT(*) FROM pages WHERE status='ok' AND content>=?",
        (score.RELEVANT,),
    ).fetchone()[0]
    return value, page_factor(ok, relevant, left > 0)


def order(
    paths: HubPaths, sites: list[dict[str, Any]], gaps: dict[str, float]
) -> list[dict[str, Any]]:
    """``sites`` best first for ``gaps`` (goal -> weighted gap); each site
    gets ``plan_value`` and ``page_factor`` (``pages_for``). No gaps: the
    order is unchanged."""
    if not gaps or not any(gaps.values()):
        return sites
    have = set(store.hosts(paths))
    top = max(gaps.values())
    for i, s in enumerate(sites):
        v, f = NEW_SITE * top, 1.0
        if store.folder(paths, s["host"]).name in have:
            try:
                with store.connect(paths, s["host"], create=False) as con:
                    v, f = _site_value(con, gaps)
            except (OSError, sqlite3.Error):
                pass
        s["plan_value"] = round(v, 4)
        s["page_factor"] = f
        s["_rank"] = i
    out = sorted(sites, key=lambda s: (-s["plan_value"], s["_rank"]))
    for s in out:
        s.pop("_rank", None)
    return out


def boosts(gaps: dict[str, float]) -> dict[str, float]:
    """Goal -> priority factor 0.6 (nothing missing) .. 1.4 (all missing)."""
    return {g: round(0.6 + 0.8 * max(0.0, min(1.0, v)), 3) for g, v in gaps.items()}
