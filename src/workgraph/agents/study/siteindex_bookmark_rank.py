# SPDX-License-Identifier: Apache-2.0
"""Which bookmarked page of a site is read first (ADR-0077 §39).

Every bookmark used to be queued at the same priority, so the queue fell back
to URL order: on a site with hundreds of bookmarks (GitHub repos, LeetCode
problems) ``PHPMailer/PHPMailer`` and ``IncredibleHacker/insta-hack`` were read
before ``donnemartin/system-design-primer``, because upper-case owners sort
first. Now each queued bookmark is ranked by how well its bookmark title and
URL match the person's goals (``siteindex_score.link``, the same scorer goal
links use), each goal's fit times its weight, so a weak match to a light goal
("data pipeline", FDE 0.7) does not beat a system-design guide. Goal topics
are specific ("system design"), so a general prep title ("rock your next
coding interview") scored 0: a title or URL with an interview-prep word
(``PREP_WORDS``) gets ``PREP_BONUS``, any other study word (``OFFER_WORDS``)
``OFFER_BONUS``, and a bookmark the sorter put in an interview round
``ROUND_BONUS``. Bookmarks still go before every other queued URL (``BASE``).
"""

from __future__ import annotations

import re
import sqlite3
from typing import TYPE_CHECKING, Any

from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study.siteindex_extract import norm_url

if TYPE_CHECKING:
    from workgraph.agents.study.siteindex_goal import Goal

BASE = 3.0  # above the home page (2.5) and any goal link (at most ~1.4)
FIT_WEIGHT = 0.6  # share of the (weighted) goal fit in the priority
PREP_BONUS = 0.5  # an interview-prep word in the title or URL
OFFER_BONUS = 0.3  # any other study word in the title or URL
ROUND_BONUS = 0.2  # the bookmark sorter placed it in an interview round
OFFER_WORDS = re.compile(
    r"course|learn|lesson|tutorial|guide|cheat|interview|question|roadmap|"
    r"problem|practice|blog|article|notes|handbook|chapter|module|system-design|"
    r"dsa|algorithm|pattern",
    re.I,
)
PREP_WORDS = re.compile(
    r"interview|system[ -]?design|low[ -]level[ -]design|\blld\b|algorithm|"
    r"data[ -]structure|\bdsa\b|leetcode|cheat[ -]?sheet|handbook",
    re.I,
)
Info = dict[str, tuple[str, str]]  # normalised url -> (bookmark title, round)


def info_of(site: dict[str, Any]) -> Info:
    """Bookmark title and round per seed URL (``crawl.candidates`` ``marks``)."""
    out: Info = {}
    for url, mark in (site.get("marks") or {}).items():
        title, rnd = [*mark, "", ""][:2] if isinstance(mark, list) else ("", "")
        out[norm_url(url)] = (str(title or ""), str(rnd or ""))
    return out


def prio(goals: list[Goal], url: str, title: str = "", rnd: str = "") -> float:
    """A bookmark's queue priority: ``BASE`` + its goal fit (0..1) + the study
    word and interview round bonuses."""
    fit = max((score.link([g], url, title).best * g.weight for g in goals), default=0)
    text = f"{url} {title}"
    if PREP_WORDS.search(text):
        word = PREP_BONUS
    elif OFFER_WORDS.search(text):
        word = OFFER_BONUS
    else:
        word = 0.0
    return BASE + FIT_WEIGHT * min(1.0, fit) + word + (ROUND_BONUS if rnd else 0.0)


def rank(con: sqlite3.Connection, goals: list[Goal], info: Info) -> int:
    """Set the priority of every queued bookmark; how many were ranked."""
    rows = con.execute("SELECT url, via FROM queue").fetchall()
    n = 0
    for url, via in rows:
        if via != "bookmark" and url not in info:
            continue
        title, rnd = info.get(url, ("", ""))
        con.execute(
            "UPDATE queue SET prio=? WHERE url=?", (prio(goals, url, title, rnd), url)
        )
        n += 1
    return n
