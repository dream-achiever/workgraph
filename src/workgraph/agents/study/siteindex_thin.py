# SPDX-License-Identifier: Apache-2.0
"""Links about a topic still under its target are read first (ADR-0077 §39.7).

The planner already boosts a whole *track* by its gap (``siteindex_planner``),
but inside a big site every queued link of a track has about the same
priority. On the real index algomaster.io had 1,657 links queued, most at
0.8 to 0.9, and *SOLID principles exercises*, the practice page the LLD
grid was missing, waited among them. Here every topic the coverage grid
counts as incomplete (``siteindex_grid.missing_topics``) lifts the links
whose text or URL words name it:

- ``from_grid``: the incomplete topics of the run's goals, with their
  meaning words (``siteindex_senses``);
- ``hit``: does a link's text or the last part of its URL name one of them;
- a *role* most of a track's topics lack (every system-design topic missed
  its cheat sheet, role ``recall``) lifts links of that role's kinds whose
  words are the track's (``/blog/system-design-cheat-sheet``);
- ``lift``: at a site's start, raise its queued links that do to at least
  their estimate + ``BONUS`` (``MAX``, so running it again changes nothing).

New links get the same bonus when they are queued (``siteindex_frontier``).
Bookmarks keep their own place; they are read first anyway.
"""

from __future__ import annotations

import sqlite3
import urllib.parse
from collections.abc import Set
from typing import Any

from workgraph.agents.study import siteindex_presets as presets
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_senses as senses
from workgraph.agents.study import siteindex_terms as terms

BONUS = 0.3
EMPTY_FIT = 0.6  # terms.match share enough for a topic with no page yet
ROLE_SHARE = 0.5  # a role missing in this share of a track's topics is thin
# goal topics (label, stems, not/with) and thin roles ({"role", "goal"})
Thin = list[dict[str, Any]]
# (goal name, topic label) pairs no page covers (siteindex_coverage.uncovered)
Uncovered = Set[tuple[str, str]]


def from_grid(
    grid: dict[str, Any], goals: list[Any], uncovered: Uncovered = frozenset()
) -> Thin:
    """The goal topics the grid has as not complete (each once); ``empty``
    when no page covers them (grid roles, or ``uncovered``: coverage gaps)."""
    by_goal = {g.name: g for g in goals}
    out: Thin = []
    seen: set[tuple[str, ...]] = set()
    for row in grid.get("goals") or []:
        g = by_goal.get(row.get("goal"))
        if g is None:
            continue
        rows = row.get("topics") or []
        missing = {t["topic"] for t in rows if not t["complete"]}
        none = _none(rows) | {lab for gn, lab in uncovered if gn == g.name}
        for role in g.targets:
            lack = sum(1 for t in rows if role in (t.get("missing") or {}))
            if rows and lack >= ROLE_SHARE * len(rows):
                out.append({"role": role, "goal": g})
        for t in g.topics:
            key = tuple(t["stems"])
            if t["label"] in missing and key not in seen:
                seen.add(key)
                out.append({**t, "empty": True} if t["label"] in none else t)
    return out


def _none(rows: list[dict[str, Any]]) -> set[str]:
    """Grid topics with no page in any role."""
    return {
        t["topic"]
        for t in rows
        if not any(int(n or 0) for n in (t.get("roles") or {}).values())
    }


def empty(
    grid: dict[str, Any], goals: list[Any], uncovered: Uncovered = frozenset()
) -> Thin:
    """The goal topics no read page covers in any role yet (each once, with
    its ``goal`` name), plus ``uncovered`` ones (coverage gaps: a grid hit on
    2 of 3 words, "LLMs ... write ... out of ..." for *fan-out on write*, is
    not a page about it): the planner pulls sites listing links about them
    (``siteindex_planner.topic_value``)."""
    by_goal = {g.name: g for g in goals}
    out: Thin = []
    seen: set[tuple[str, ...]] = set()
    for row in grid.get("goals") or []:
        g = by_goal.get(row.get("goal"))
        if g is None:
            continue
        none = _none(row.get("topics") or []) | {
            lab for gn, lab in uncovered if gn == g.name
        }
        for t in g.topics:
            key = tuple(t["stems"])
            if t["label"] in none and key not in seen:
                seen.add(key)
                out.append({**t, "goal_name": g.name, "empty": True})
    return out


def _bag(anchor: str, url: str) -> set[str]:
    # the page's own name, not its folder: under /computer-networks/ every
    # page (even "join-community") named the topic
    last = urllib.parse.urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    return set(terms.words(f"{anchor} {terms.slug_words('/' + last)}"))


def named(topics: Thin, anchor: str, url: str) -> list[dict[str, Any]]:
    """The topics of ``topics`` a link's text or last URL part names: all
    their words, or for an ``empty`` topic (no page at all yet) most of a
    3+ word phrase ("fanout" names *fan-out on write*: nothing else does)."""
    bag = _bag(anchor, url)
    return [
        t
        for t in topics
        if "stems" in t
        and terms.match(tuple(t["stems"]), bag)
        >= (EMPTY_FIT if t.get("empty") else 1.0)
        and senses.fits(t, bag)
    ]


def hit(thin: Thin, anchor: str, url: str) -> bool:
    if not thin:
        return False
    if named(thin, anchor, url):
        return True
    role = presets.ROLE_OF.get(score.url_kind(url), "")
    return bool(role) and any(
        t.get("role") == role
        and score.field_score(t["goal"], f"{anchor} {terms.slug_words(url)}")[0] > 0
        for t in thin
    )


def lift(con: sqlite3.Connection, thin: Thin) -> int:
    """Raise queued links about a thin topic; how many were raised."""
    if not thin:
        return 0
    rows = con.execute(
        "SELECT q.url, q.anchor, q.prio, COALESCE(i.est, q.prio) AS est "
        "FROM queue q LEFT JOIN inventory i ON i.url=q.url "
        "WHERE q.via NOT IN ('bookmark','home','refresh')"
    ).fetchall()
    n = 0
    for url, anchor, prio, est in rows:
        want = float(est or 0) + BONUS
        if (prio or 0) < want and hit(thin, anchor or "", url):
            con.execute("UPDATE queue SET prio=? WHERE url=?", (want, url))
            n += 1
    return n
