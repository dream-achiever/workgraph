# SPDX-License-Identifier: Apache-2.0
"""Think before you code: one problem, planned out loud first (ADR-0088).

Half of the failed submissions in a typical history are "wrong on an
ordinary case": the idea was off, not the typing. More problems do not fix
that; planning does. ``career coding drill`` picks the next problem from
``career coding next`` (finish, re-solve, redo, new) and, BEFORE it opens
the problem, asks for the plan an interviewer wants to hear:

- the idea and its invariant (what stays true after each step);
- the complexity the constraints allow and the one you will write;
- the edge cases you will trace by hand, weighted by YOUR mistake
  patterns (``mistakes.LABELS``).

``check_plan`` marks what the plan said. Then a timer runs until you say
you solved it (or gave up); each drill is a line in ``drills.jsonl``. The
next ``career coding sync`` shows whether it was accepted.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career.coding import store as cstore
from workgraph.agents.context import HubPaths

ORDER = ("finish", "resolve", "redo", "new")
OA_TARGET = 1600  # contest rating that clears most online assessments
_COMPLEXITY = re.compile(r"\bO\s*\(\s*[^)]+\)|\b(linear|log(?:arithmic)?|quadratic|"
                         r"n\s*log\s*n|constant)\b", re.I)  # fmt: skip
_INVARIANT = re.compile(
    r"\b(invariant|always|holds|after each|at every step|loop keeps|window|"
    r"two pointers?|monotonic|stack|heap|prefix|dp\[|state|greedy|sorted|"
    r"visited|frontier)\b",
    re.I,
)
EDGE_WORDS: dict[str, tuple[str, ...]] = {
    "edge-tiny": ("empty", "n=0", "n = 0", "one element", "single", "n=1", "n = 1"),
    "edge-negative": ("negative", "all-negative", "below zero"),
    "edge-extreme": ("overflow", "max", "int_max", "int_min", "limit", "large"),
    "index": ("bound", "index", "i+1", "i-1", "last element", "first element"),
    "null": ("null", "none", "empty tree", "missing key"),
    "too-slow": ("constraint", "1e5", "10^5", "time limit"),
}


def drills_path(paths: HubPaths) -> Path:
    return cstore.coding_dir(paths) / "drills.jsonl"


def pick(
    nxt: dict[str, list[Any]], skip: set[str] | None = None
) -> tuple[str, Any] | None:
    """The first problem in ``ORDER`` not in ``skip`` (keys)."""
    skip = skip or set()
    for kind in ORDER:
        for p in nxt.get(kind) or []:
            if p.key not in skip:
                return kind, p
    return None


def weak_labels(mistakes: dict[str, Any], n: int = 2) -> list[str]:
    """Your ``n`` most common mistake labels that a plan can prevent."""
    labels = mistakes.get("labels") or {}
    ranked = sorted(labels.items(), key=lambda kv: -int(kv[1]))
    return [k for k, _ in ranked if k in EDGE_WORDS or k == "logic"][:n]


def prompts(weak: list[str]) -> list[tuple[str, str]]:
    from workgraph.agents.career.coding.mistakes import LABELS

    edge = ", ".join(
        LABELS[w][0].lower() for w in weak if w in EDGE_WORDS and w in LABELS
    )
    return [
        ("idea", "The idea and its invariant: what stays true after each step?"),
        ("complexity", "Complexity the constraints allow, and the one you will write?"),
        (
            "edges",
            "Edge cases you will trace by hand before submitting"
            + (f" (your history: {edge})" if edge else "")
            + "?",
        ),
    ]


def check_plan(plan: dict[str, str], weak: list[str]) -> dict[str, bool]:
    """What the plan covered: an invariant, a complexity, your edge cases."""
    text = " ".join(plan.values()).lower()
    out = {
        "an invariant or pattern": bool(_INVARIANT.search(text)),
        "a complexity": bool(_COMPLEXITY.search(text)),
    }
    for w in weak:
        if w in EDGE_WORDS:
            out[f"edge: {w}"] = any(x in text for x in EDGE_WORDS[w])
    if not any(w in EDGE_WORDS for w in weak):
        out["edge cases"] = any(x in text for ws in EDGE_WORDS.values() for x in ws)
    return out


def record(paths: HubPaths, row: dict[str, Any]) -> None:
    from workgraph.agents.career import store

    store.append_row(drills_path(paths), row)


def recent(
    paths: HubPaths, days: int = 14, today: dt.date | None = None
) -> list[dict[str, Any]]:
    from workgraph.agents.career import store

    today = today or clock.today()
    since = (today - dt.timedelta(days=days)).isoformat()
    return [
        r for r in store.read_rows(drills_path(paths)) if str(r.get("at", "")) >= since
    ]


def oa_line(profiles: dict[str, Any]) -> str:
    best = max((int(p.get("rating") or 0) for p in profiles.values()), default=0)
    if not best:
        return ""
    gap = OA_TARGET - best
    return f"contest rating {best}; online-assessment target {OA_TARGET} " + (
        f"({gap} to go: one timed contest a week)" if gap > 0 else "(reached)"
    )
