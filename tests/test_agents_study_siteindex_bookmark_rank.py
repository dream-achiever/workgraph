# SPDX-License-Identifier: Apache-2.0
"""Bookmarks that fit the goals are read first, not in URL order."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import bookmarks
from workgraph.agents.study import siteindex_bookmark_rank as bm
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 1)
H = "github.com"
PRIMER = "https://github.com/donnemartin/system-design-primer"
HANDBOOK = "https://github.com/yangshun/tech-interview-handbook"
MAILER = "https://github.com/PHPMailer/PHPMailer"
ALEXA = "https://github.com/Alexa/skill-sample"
MARKS = {
    PRIMER: (
        "donnemartin/system-design-primer: Learn how to design large-scale "
        "systems. Prep for the system design interview.",
        "hld",
    ),
    HANDBOOK: (
        "yangshun/tech-interview-handbook: Materials to help you rock your next "
        "coding interview",
        "",
    ),
    MAILER: ("GitHub - PHPMailer/PHPMailer: The classic email sending library", ""),
    ALEXA: ("alexa/skill-sample: a fact skill", ""),
}


def _goals() -> list[gm.Goal]:
    return [gm.from_text("sd", "system design, distributed systems, caching, sharding")]


def _paths(tmp_path: Path) -> HubPaths:
    paths = HubPaths(home=tmp_path)
    items: dict[str, dict[str, Any]] = {
        url: {"host": H, "route": "study", "type": "repo", "title": t, "round": r}
        for url, (t, r) in MARKS.items()
    }
    bookmarks.save(paths, {"scanned": DAY.isoformat(), "items": items})
    return paths


def _order(paths: HubPaths, goals: list[gm.Goal] | None) -> list[str]:
    site = next(s for s in crawl.candidates(paths, alive=False) if s["host"] == H)

    def web(url: str, private: dict[str, str] | None = None) -> bytes:
        raise OSError("offline")

    crawl.crawl(paths, site, max_pages=0, get=web, pause=0, today=DAY, goals=goals)
    with store.connect(paths, H, create=False) as con:
        return [str(r["url"]) for r in store.pop(con, 99)]


def test_candidates_keep_each_bookmarks_title_and_round(tmp_path: Path) -> None:
    site = next(
        s for s in crawl.candidates(_paths(tmp_path), alive=False) if s["host"] == H
    )
    info = bm.info_of(site)
    assert info[PRIMER] == MARKS[PRIMER]
    assert info[MAILER][1] == ""


def test_prio_puts_goal_and_prep_bookmarks_above_off_topic_ones() -> None:
    goals = _goals()
    primer = bm.prio(goals, PRIMER, *MARKS[PRIMER])
    handbook = bm.prio(goals, HANDBOOK, *MARKS[HANDBOOK])
    mailer = bm.prio(goals, MAILER, *MARKS[MAILER])
    assert primer > handbook > mailer == bm.BASE
    # every bookmark stays ahead of the home page (2.5) and goal links
    assert mailer > 2.5


def test_prio_without_goals_still_uses_study_words_and_round() -> None:
    assert bm.prio([], HANDBOOK, *MARKS[HANDBOOK]) == bm.BASE + bm.PREP_BONUS
    assert bm.prio([], MAILER, *MARKS[MAILER]) == bm.BASE
    assert bm.prio([], MAILER, "", "hld") == bm.BASE + bm.ROUND_BONUS


def test_info_of_tolerates_sites_without_marks() -> None:
    assert bm.info_of({"host": H, "seeds": [PRIMER]}) == {}
    assert bm.info_of({"marks": {PRIMER: "not a list"}}) == {
        bm.norm_url(PRIMER): ("", "")
    }


def test_goal_crawl_reads_the_fitting_bookmark_first_not_url_order(
    tmp_path: Path,
) -> None:
    # URL order alone puts upper-case owners first (Alexa, PHPMailer)
    assert sorted(MARKS)[:2] == [ALEXA, MAILER]
    order = _order(_paths(tmp_path), _goals())
    assert order[:2] == [PRIMER, HANDBOOK]
    assert set(order[2:]) == {ALEXA, MAILER}


def test_existing_queue_is_ranked_again_on_the_next_run(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _order(paths, None)  # first run: seeded
    with store.connect(paths, H, create=False) as con:  # an old flat queue
        con.execute("UPDATE queue SET prio=3.0")
    assert _order(paths, _goals())[0] == PRIMER
