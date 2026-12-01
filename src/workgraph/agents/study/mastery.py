# SPDX-License-Identifier: Apache-2.0
"""How well each concept is known, from every graded attempt (ADR-0093 §1).

Bayesian Knowledge Tracing per concept: ``p`` is the probability the concept
is known. It starts at ``P_L0``; each graded attempt (a quiz or mock score, a
self-rating, a career review) is evidence. A score of 6/10 or more counts as a
correct answer; partial credit softens the evidence, so a 6 is weaker proof
than a 10 and a 5 is weaker proof of not knowing than a 0. After the evidence
the concept may be learned (``P_T``). Spaced repetition decides *when* a
question comes back; mastery decides *which concept* needs it most, so the
day's due reviews of the weakest concepts come first.

State: ``~/.agents/study/mastery.json`` =
``{"concepts": {<lower-case name>: {"name", "p", "n", "last", "sources"}}}``.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, study_dir

P_L0, P_T, GUESS, SLIP = 0.2, 0.1, 0.2, 0.1
CORRECT = 6.0  # a 0-10 score at or above this is a correct answer
MAX_SOURCES = 8


def mastery_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "mastery.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(mastery_path(paths))
    return data if isinstance(data.get("concepts"), dict) else {"concepts": {}}


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = mastery_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def norm(concept: str) -> str:
    return " ".join(concept.strip().lower().split())


def credit(score: float) -> float:
    """How much an answer counts as correct (0..1): 6 -> 0.75, 10 -> 1, 0 -> 0."""
    s = min(10.0, max(0.0, float(score)))
    if s >= CORRECT:
        return 0.75 + 0.25 * (s - CORRECT) / (10 - CORRECT)
    return 0.25 * s / CORRECT


def update(p: float, score: float) -> float:
    """One BKT step: posterior from the (partial) evidence, then learning."""
    right = p * (1 - SLIP) / (p * (1 - SLIP) + (1 - p) * GUESS)
    wrong = p * SLIP / (p * SLIP + (1 - p) * (1 - GUESS))
    c = credit(score)
    post = c * right + (1 - c) * wrong
    return post + (1 - post) * P_T


def observe(
    paths: HubPaths, concept: str, score: float, source: str, day: dt.date
) -> dict[str, Any] | None:
    """Record one graded attempt on ``concept``; returns its new row."""
    key = norm(concept)
    if not key:
        return None
    data = load(paths)
    row = data["concepts"].setdefault(
        key, {"name": concept.strip(), "p": P_L0, "n": 0, "last": "", "sources": []}
    )
    row["p"] = round(update(float(row.get("p", P_L0)), score), 4)
    row["n"] = int(row.get("n", 0)) + 1
    row["last"] = day.isoformat()
    if source:
        srcs = [s for s in row.get("sources") or [] if s != source]
        row["sources"] = [*srcs, source][-MAX_SOURCES:]
    save(paths, data)
    return dict(row)


def get(paths: HubPaths, concept: str) -> dict[str, Any] | None:
    row = load(paths)["concepts"].get(norm(concept))
    return dict(row) if isinstance(row, dict) else None


def weakest(paths: HubPaths, n: int) -> list[dict[str, Any]]:
    """The ``n`` least-known concepts (lowest p; more evidence first on ties)."""
    rows = [
        {"concept": k, **v}
        for k, v in load(paths)["concepts"].items()
        if isinstance(v, dict)
    ]
    rows.sort(
        key=lambda r: (float(r.get("p", P_L0)), -int(r.get("n", 0)), r["concept"])
    )
    return rows[: max(0, n)]


def ranker(paths: HubPaths) -> Callable[[dict[str, Any]], float]:
    """A sort key for review questions: p(known) of their concept, 1.0 when
    the concept has no evidence yet (they keep the scheduler's order)."""
    concepts = load(paths)["concepts"]

    def rank(q: dict[str, Any]) -> float:
        row = concepts.get(norm(str(q.get("concept") or "")))
        return float(row.get("p", 1.0)) if isinstance(row, dict) else 1.0

    return rank


def observe_key(
    paths: HubPaths, key: str, score: float, source: str, day: dt.date
) -> None:
    """Record an attempt on study question ``<pack>#<n>`` under its concept.

    Never raises: mastery is a side record and must not lose the attempt."""
    from workgraph.agents.study import srs
    from workgraph.agents.study.runner import packs_dir

    try:
        q = srs.question(packs_dir(paths), key)
        if q is not None:
            observe(paths, str(q.get("concept") or ""), score, source, day)
    except (OSError, ValueError):
        return
