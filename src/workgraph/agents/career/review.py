# SPDX-License-Identifier: Apache-2.0
"""Spaced review for career items, on study's Leitner boxes (``study.srs``).

Keys: ``bank:<id>`` (a debrief bank question) and ``mock:<mock id>:<line>``
(a rubric line a mock scored weak). Kept in ``~/.agents/career/review.json``,
apart from study's ``srs.json`` whose keys must be pack questions.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any, cast

from workgraph.agents.career import store
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

srs = feature_hooks.load("study.srs")

RATINGS = srs.RATINGS
INTERVALS = srs.INTERVALS


def review_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "review.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = store.read_obj(review_path(paths))
    if not isinstance(data.get("items"), dict):
        data["items"] = {}
    return data


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    store.write_obj(review_path(paths), data)


def schedule(data: dict[str, Any], key: str, score: float, day: dt.date) -> int:
    """Seed or move ``key`` by a 0-10 score: weak comes back tomorrow."""
    return cast(int, srs.graded(data, key, score, day))


def due(data: dict[str, Any], day: dt.date, limit: int) -> list[str]:
    return cast("list[str]", srs.due(data, day, limit))


def concept_of(paths: HubPaths, key: str) -> str:
    """The concept a career item practises, for per-concept mastery.

    ``bank:<id>``: the bank question's first tag, else its kind;
    ``story:<id>``: behavioural (STAR); ``mock:<id>:<line>``: the rubric line."""
    kind, _, rest = key.partition(":")
    if kind == "story":
        return "behavioural (STAR stories)"
    if kind == "mock":
        return rest.rpartition(":")[2].replace("_", " ").strip()
    if kind == "bank":
        from workgraph.agents.career import debrief

        for q in debrief.load_bank(paths).get("questions") or []:
            if isinstance(q, dict) and str(q.get("id")) == rest:
                tags = [str(t) for t in q.get("tags") or [] if str(t).strip()]
                return tags[0] if tags else str(q.get("kind") or "")
    return ""


def record(paths: HubPaths, key: str, score: float, day: dt.date) -> None:
    """A graded career attempt also counts as evidence of its concept's
    mastery (``study.mastery``, ADR-0093 §1). Never raises."""
    mastery = feature_hooks.load("study.mastery")

    try:
        concept = concept_of(paths, key)
        if concept:
            mastery.observe(paths, concept, score, f"career:{key}", day)
    except (OSError, ValueError):
        return
