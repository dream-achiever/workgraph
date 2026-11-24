# SPDX-License-Identifier: Apache-2.0
"""Spaced review for career items, on study's Leitner boxes (``study.srs``).

Keys: ``bank:<id>`` (a debrief bank question) and ``mock:<mock id>:<line>``
(a rubric line a mock scored weak). Kept in ``~/.agents/career/review.json``,
apart from study's ``srs.json`` whose keys must be pack questions.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.career import store
from workgraph.agents.context import HubPaths
from workgraph.agents.study import srs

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
    return srs.graded(data, key, score, day)


def due(data: dict[str, Any], day: dt.date, limit: int) -> list[str]:
    return srs.due(data, day, limit)
