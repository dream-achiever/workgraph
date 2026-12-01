# SPDX-License-Identifier: Apache-2.0
"""Your goal's gaps choose the day's concept (ADR-0077 §39.13).

The site index measures, per goal track and topic, how well the pages you
have cover your goal (``siteindex_grid``). The daily concept was picked from
the curriculum by role rotation and weak notes only, so a track the index
showed as thin (behavioural 56%, FDE 58%) got no more study days than a
complete one. Here a curriculum concept that names a topic still below its
target earns a bonus: the gap of that topic's track. ``runner`` subtracts it
from the weak-notes rank, so among a role's concepts left the one that
closes the biggest goal gap comes first; ties keep curriculum order.

Local and read-only. Without goals (or without a site index) there is no
bonus and the pick is exactly as before.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_terms as terms

Bonus = Callable[[str], float]


def weak_topics(grid: dict[str, Any]) -> list[tuple[tuple[str, ...], float, str]]:
    """(topic stems, its track's gap, label) for every incomplete topic."""
    out = []
    for g in grid.get("goals") or []:
        gap = float(g.get("gap") or 0.0)
        for t in g.get("topics") or []:
            if not t.get("complete") and gap > 0:
                label = str(t["topic"])
                out.append((tuple(label.split()), gap, label))
    return out


def bonus_from(grid: dict[str, Any]) -> Bonus:
    weak = weak_topics(grid)

    def bonus(concept: str) -> float:
        bag = set(terms.words(concept))
        return max((terms.match(st, bag) * gap for st, gap, _ in weak), default=0.0)

    return bonus


def gap_bonus(paths: HubPaths, cfg: Any) -> Bonus | None:
    """The bonus for today's goal gaps, or None without goals or index."""
    if not getattr(cfg, "site_index", False):
        return None
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study import siteindex_grid as gridmod

    goals = frontier.for_run(paths, cfg)
    if not goals:
        return None
    return bonus_from(gridmod.build(paths, goals))
