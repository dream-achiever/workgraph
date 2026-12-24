# SPDX-License-Identifier: Apache-2.0
"""How much a concept's pick score rises: round, backed, goal-gap and ready
bonuses, and the basics picker

Split out of :mod:`workgraph.agents.study.runner` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import (
    StudyConfig,
)
from workgraph.agents.study.core import basics
from workgraph.agents.study.pack.runner_partial import (
    adopt_stale_partial as adopt_stale_partial,
)
from workgraph.agents.study.pack.runner_pick import Log
from workgraph.agents.study.pack.runner_steps import (
    RETRY_AFTER_FAILURE as RETRY_AFTER_FAILURE,
)
from workgraph.agents.study.pack.runner_steps import (
    core_before_publish as core_before_publish,
)


def basics_picker(
    paths: HubPaths, cfg: StudyConfig, history: list[dict[str, Any]]
) -> Callable[[set[str]], str | None] | None:
    """A prerequisite you lack, when today may be a basics day (basics.py)."""
    if not basics.due_today(history, cfg.basics_every):
        return None
    return lambda done: basics.next_gap(basics.load(paths), done)


def _goal_gap_bonus(paths: HubPaths, cfg: Any, log: Any) -> Any:
    """concept -> bonus for the goal topics it names that are still thin
    (``siteindex_concepts``); None without goals. Never blocks a pack."""
    from workgraph.agents.study.siteindex import concepts as siteindex_concepts

    try:
        bonus = siteindex_concepts.gap_bonus(paths, cfg)
    except Exception as exc:  # the index is optional for the daily pack
        report.exception("study", "_goal_gap_bonus", exc)
        log(f"goal gaps not used: {type(exc).__name__}: {exc}")
        return None
    if bonus is not None:
        log("goal gaps: concepts that close a thin goal topic come first")
    return bonus


ROUND_BONUS = 0.5  # a role an interview round tests beats one no round tests


# plus this much by your readiness in that round (readiness.py): weakest first
READY_BONUS = {"no evidence": 0.2, "gap": 0.15, "close": 0.05, "ready": 0.0}


def _round_bonus(
    paths: HubPaths, known: set[str], day: dt.date, log: Log
) -> Callable[[str], float] | None:
    """role id -> how much a concept of that role helps pass a real round:
    ``ROUND_BONUS`` when a round of the active target (else any round) tests
    the role, plus ``READY_BONUS`` of that round's readiness. None on error."""
    from workgraph.agents.study.pack import readiness, targets

    try:
        want = set(targets.roles(targets.active(paths, day), known))
        want = want or {r for r in targets.ROLE_OF.values() if r in known}
        level = {
            targets.ROLE_OF.get(r["round"], ""): r["level"]
            for r in readiness.rows(paths, list(targets.ROUNDS), day)
        }
    except Exception as exc:  # the goal weight is optional for the daily pack
        report.exception("study", "_round_bonus", exc)
        log(f"round weight not used: {type(exc).__name__}: {exc}")
        return None

    def bonus(role_id: str) -> float:
        if role_id not in want:
            return 0.0
        return ROUND_BONUS + READY_BONUS.get(level.get(role_id, ""), 0.2)

    return bonus


BACKED_BONUS = 0.3  # a concept your bookmarks cover comes before one they miss


# index_first: more than any weak-notes or goal-gap score can make up, so a
# concept your indexed pages back always comes before one they miss
INDEX_FIRST_BONUS = 1.0


def _backed_bonus(paths: HubPaths, cfg: Any, log: Any) -> Any:
    """concept -> ``BACKED_BONUS`` when at least two pages from your
    bookmarked sites back it (``siteindex_ground``), so the day's pack can
    teach from them; None without the site index. Never blocks a pack."""
    if not getattr(cfg, "site_index", False):
        return None
    from workgraph.agents.study.siteindex import ground as siteindex_ground

    cache: dict[str, float] = {}

    def bonus(concept: str) -> float:
        key = concept.strip().lower()
        if key not in cache:
            try:
                n = len(siteindex_ground.pages_for(paths, concept, k=2))
            except Exception:  # the index is optional for the daily pack
                report.exception("study", "bonus")
                n = 0
            cache[key] = bonus_size if n >= siteindex_ground.MIN_PAGES else 0.0
        return cache[key]

    first = getattr(cfg, "index_first", False)
    bonus_size = INDEX_FIRST_BONUS if first else BACKED_BONUS
    log("bookmarks: concepts your sites cover come first")
    return bonus
