# SPDX-License-Identifier: Apache-2.0
"""A revisit day asks you to recall the old pack before it shows it again.

A concept you answered weakly comes back ``learn.REVISIT_MIN_AGE`` days later
(``learn.next_revisit``). Writing a new pack about it was a repeat: new
wording of what you already read, new chances for a wrong claim, and no
moment where you had to pull the idea out of memory. Retrieval practice
(spaced, active recall) is what makes an idea last, so a revisit pack is the
old, already checked pack with a recall step in front:

1. explain the concept from memory (problem, obvious fix, why it breaks, fix);
2. say what is wrong with each mistaken belief you showed last time;
3. answer the old questions before you look;

then the old pack, unchanged, to check yourself against. No model runs, so a
revisit can never add a wrong claim. Without the old pack (deleted, unreadable,
no questions) the day falls back to writing the pack again.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

TITLE = "Recall first"
MAX_MISTAKES = 3
MAX_QUESTIONS = 3
# fields of the old pack a revisit shows again (its checked content)
KEEP = (
    "schema_version", "role", "role_title", "title", "depth", "tier", "one_liner",
    "why_it_matters", "key_points", "pitfalls", "diagram", "comparison", "visuals",
    "primer", "understand", "questions", "models", "sources", "reading",
    "star_story",
)  # fmt: skip


def load_old(packs: Path, name: str) -> dict[str, Any] | None:
    """The old pack ``name`` when it can be shown again, else None."""
    from workgraph.agents.study.core.packs import load_pack

    if not name:
        return None
    try:
        old = load_pack(packs / name)
    except (OSError, ValueError):
        return None
    return old if old.get("questions") else None


def prompts(old: dict[str, Any], concept: str, mistakes: list[str]) -> list[str]:
    """What to answer from memory, before the old pack is shown."""
    out = [
        f"Without looking: explain {concept} in two minutes. Start with the "
        "problem, then the obvious fix, why it breaks, and the real fix."
    ]
    out += [
        f"Last time you believed: “{m.strip()}”. What is wrong with that, "
        "and what is true instead?"
        for m in mistakes[:MAX_MISTAKES]
        if m.strip()
    ]
    out += [
        str(q.get("q") or "").strip()
        for q in (old.get("questions") or [])[:MAX_QUESTIONS]
        if isinstance(q, dict) and str(q.get("q") or "").strip()
    ]
    return out


def revisit_pack(
    old: dict[str, Any],
    old_name: str,
    concept: str,
    mistakes: list[str],
    day: dt.date,
) -> dict[str, Any]:
    """Today's revisit pack: the recall step, then the old pack's content."""
    pack = {k: old[k] for k in KEEP if k in old}
    pack.update(
        concept=concept,
        source="revisit",
        recall={
            "from": old_name,
            "from_day": old_name[:10],
            "days_ago": _days_ago(old_name, day),
            "prompts": prompts(old, concept, mistakes),
            "mistakes": [m for m in mistakes[:MAX_MISTAKES] if m.strip()],
        },
        notes_review=[],  # the old pack already staged its fixes for your notes
    )
    return pack


def _days_ago(name: str, day: dt.date) -> int:
    try:
        return (day - dt.date.fromisoformat(name[:10])).days
    except ValueError:
        return 0


def markdown(block: object) -> str:
    """The recall section; "" when the pack is not a revisit."""
    if not isinstance(block, dict) or not block.get("prompts"):
        return ""
    ago = int(block.get("days_ago") or 0)
    when = f"{ago} days ago" if ago > 1 else "before"
    lines = [
        f"You studied this {when} ({block.get('from_day', '')}). Answer these "
        "from memory first, out loud or on paper; only then read on and check "
        "yourself against the pack below.",
        "",
    ]
    lines += [f"{n}. {p}" for n, p in enumerate(block["prompts"], 1)]
    return "\n".join(lines)
