# SPDX-License-Identifier: Apache-2.0
"""A learning route across all your websites, per goal (ADR-0077 §39.4).

For each topic of a goal, in the goal's own topic order (a preset lists
basics before advanced ideas), the best page for each step:

1. ``learn`` at foundation level, then intermediate (explain it);
2. ``read`` (a deep article or case study);
3. ``practice`` (problems, interview questions);
4. ``recall`` (a cheatsheet), then anything expert.

One page per step, from any site, skipping pages done
(``siteindex_practice.mark_done`` / ``study site done``). ``next_steps``
interleaves the goals by weight x gap, so the biggest, emptiest track comes
up most often.
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_grid as grid
from workgraph.agents.study.siteindex_goal import Goal

STEPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("learn", ("foundation",)),
    ("learn", ("intermediate",)),
    ("read", ("foundation", "intermediate")),
    ("practice", ("foundation", "intermediate")),
    ("recall", ("foundation", "intermediate", "expert")),
    ("read", ("expert",)),
    ("practice", ("expert",)),
    ("learn", ("expert",)),
)


def _done(paths: HubPaths) -> set[str]:
    from workgraph.agents.study import siteindex_practice as practice

    return set(practice.progress(paths)["done"])


def route(
    paths: HubPaths,
    goal: Goal,
    found: dict[tuple[str, str], list[dict[str, Any]]] | None = None,
    done: set[str] | None = None,
) -> list[dict[str, Any]]:
    """The goal's steps, topic by topic (pages done are left out)."""
    found = found if found is not None else grid.pages_by_topic(paths, [goal])
    done = done if done is not None else _done(paths)
    used: set[str] = set()
    out = []
    for t in grid._topics(goal):
        pages = found.get((goal.name, t["label"])) or []
        for role, levels in STEPS:
            pick = next(
                (
                    p
                    for p in pages
                    if role in p.get("roles", [p["role"]])
                    and p["level"] in levels
                    and p["url"] not in done
                    and p["url"] not in used
                ),
                None,
            )
            if pick is not None:
                used.add(pick["url"])
                out.append(
                    {"goal": goal.name, "topic": t["label"], "step": role, **pick}
                )
    return out


def next_steps(
    paths: HubPaths,
    goals: list[Goal],
    n: int = 10,
    gaps: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """The next ``n`` steps over all goals, weighted by weight x (gap + 0.2)."""
    found = grid.pages_by_topic(paths, goals)
    done = _done(paths)
    routes = {g.name: route(paths, g, found, done) for g in goals}
    share = {g.name: g.weight * ((gaps or {}).get(g.name, 0.5) + 0.2) for g in goals}
    credit = dict.fromkeys(share, 0.0)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    while len(out) < n and any(routes.values()):
        for k in credit:
            credit[k] += share[k] if routes[k] else 0.0
        g = max((k for k in credit if routes[k]), key=lambda k: credit[k])
        credit[g] -= sum(share.values())
        step = routes[g].pop(0)
        if step["url"] not in seen:
            seen.add(step["url"])
            out.append(step)
    return out
