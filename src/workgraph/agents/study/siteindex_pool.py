# SPDX-License-Identifier: Apache-2.0
"""Practice a track's principles through its problems (§39.8).

A principle is rarely the title of a practice problem: no page is called
"practise the SOLID principles", yet every machine-coding problem (design a
parking lot, an LRU cache, a rate limiter) is exactly that practice. In the
real grid the LLD topics SOLID, UML class diagram and clean code stayed at
``practice 0/2`` while the track's machine-coding topic had its problems.

A preset may name a **practice pool** (``practice_pool``: topics whose
practice pages count as practice for every topic of the track) and accept
**katas** (``katas``: each built-in ``workgraph agents career kata`` whose
tests you passed counts once): writing the code is the practice. The grid
shows where the count came from, and suggests the next kata to write.
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.agents.study import siteindex_presets as presets
from workgraph.agents.study import siteindex_terms as terms
from workgraph.agents.study.siteindex_goal import Goal


def _meta(goal: Goal) -> dict[str, Any]:
    name = goal.name.rsplit("/", 1)[-1]
    known = name in presets.META or name in presets.EXTRA
    return presets.meta(name) if known else {}


def pool_topics(goal: Goal) -> set[tuple[str, ...]]:
    """Stems of the topics whose practice pages the whole track shares."""
    return set(terms.phrases(str(_meta(goal).get("practice_pool") or "")))


def takes_katas(goal: Goal) -> bool:
    return bool(_meta(goal).get("katas"))


def katas(paths: HubPaths) -> tuple[list[str], list[str]]:
    """(katas whose tests passed, built-in katas not passed yet)."""
    try:
        kata = feature_hooks.load("career.kata")
    except ImportError:  # pragma: no cover - career is part of workgraph
        return [], []
    passed = sorted(
        {str(r.get("kata")) for r in kata.history(paths) if r.get("tests_ok")}
    )
    todo = [k.name for k in kata.all_katas() if k.name not in passed]
    return passed, todo


def shared(
    paths: HubPaths, goal: Goal, cells: dict[tuple[str, str], dict[str, Any]]
) -> dict[str, Any]:
    """{"n": practice items the track shares, "from": where, "next": a kata to
    write}; n is 0 for a track without a pool or katas."""
    pool, with_katas = pool_topics(goal), takes_katas(goal)
    if not pool and not with_katas:
        return {"n": 0, "from": "", "next": ""}
    urls: set[str] = set()
    for t in goal.topics:
        if tuple(t["stems"]) in pool:
            c = cells.get((goal.name, t["label"])) or {}
            urls |= set(c.get("practice_urls") or ())
    passed, todo = katas(paths) if with_katas else ([], [])
    where = []
    if urls:
        where.append(f"{len(urls)} problem page{'s' if len(urls) != 1 else ''}")
    if passed:
        where.append(f"{len(passed)} kata{'s' if len(passed) != 1 else ''}")
    return {
        "n": len(urls) + len(passed),
        "from": " + ".join(where),
        "next": todo[0] if todo else "",
    }
