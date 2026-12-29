# SPDX-License-Identifier: Apache-2.0
"""A discovered site joins on its own pages, not on link texts (ADR-0077 §39).

``sources.auto_decide`` approved a site by the words of the links to it, so
product manuals and front pages with one good link text joined. ``sample``
reads up to ``PAGES`` of the site's own pages with the crawler itself (robots
rules, pauses, readers) into a throwaway folder and scores them like any
page; nothing reaches your index. ``enough`` pages that fit a goal let the
site in.

Ten pages never turn a site *away*: of 314 indexed sites, 44 had no good page
among their first ten and 24 of those were good sites (a home page, tag lists
and old posts come first). Such a site stays suggested with what was read
(``own`` in ``sources.json``), and is read again after ``AGAIN_DAYS``.
"""

from __future__ import annotations

import datetime as dt
import tempfile
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import score, store
from workgraph.agents.study.siteindex.goal import Goal

PAGES = 10  # of the site's own pages, best links first
GOOD = 3  # of them that fit a goal: 13 of 179 sites let in were weak (2026-12-28)
AGAIN_DAYS = 90
EMPTY_DAYS = 7  # nothing could be read: down, or this Mac lost its network
PER_RUN = 4  # sites sampled per job run ...
STEP_SECONDS = 90.0  # ... and their time: a longer step would wait for ever
MINUTES = 1.0  # per site: ten pages with the one-second pause fit
SHOWN = 3  # titles kept as evidence


def enough(own: dict[str, Any]) -> bool:
    return int(own.get("good") or 0) >= GOOD


def fresh(row: dict[str, Any], today: dt.date) -> bool:
    """The site's own pages were read lately: no need to read them again."""
    own = row.get("own") or {}
    try:
        day = dt.date.fromisoformat(str(own.get("day")))
    except ValueError:
        return False
    return (today - day).days < (AGAIN_DAYS if own.get("read") else EMPTY_DAYS)


def sample(
    row: dict[str, Any],
    goals: list[Goal],
    today: dt.date,
    minutes: float = MINUTES,
    **crawl_args: Any,
) -> dict[str, Any]:
    """``{"day", "read", "good", "titles"}`` of up to ``PAGES`` own pages, the
    best titles first. A dead host reads 0: tried again after ``EMPTY_DAYS``."""
    from workgraph.agents.study.siteindex import crawl, sources

    host = str(row["host"])
    seeds = [str(u) for u in row.get("seeds") or []] or [f"https://{host}/"]
    site = sources._row(seeds[0], True, "discovered") | {"host": host, "seeds": seeds}
    with tempfile.TemporaryDirectory(prefix="workgraph-admit-") as tmp:
        paths = HubPaths(home=Path(tmp))
        crawl.crawl(
            paths, site, max_pages=PAGES, minutes=minutes, goals=goals, today=today,
            **crawl_args,
        )  # fmt: skip
        with store.connect(paths, host) as con:
            pages = con.execute(
                "SELECT title, url, content FROM pages WHERE status='ok' "
                "ORDER BY content DESC, url LIMIT ?",
                (PAGES,),
            ).fetchall()
    # one page under several addresses is one page: a front page read three
    # times let a site in on its own (2026-12-29)
    own: dict[str, float] = {}
    for p in pages:  # best first
        name = str(p["title"] or p["url"]).strip()
        own.setdefault(name[:100], float(p["content"] or 0))
    return {
        "day": today.isoformat(),
        "read": len(pages),
        "good": sum(1 for s in own.values() if s >= score.RELEVANT),
        "titles": list(own)[:SHOWN],
    }
