# SPDX-License-Identifier: Apache-2.0
"""Incident and behavioural concepts are taught for the STAR round.

A goal of the daily pack is "discuss production incidents in STAR format".
A pack about incident command, postmortems or on-call that teaches only the
mechanics leaves the interview half out: how to tell YOUR incident as
Situation, Task, Action, Result (+ Learning), with the follow-ups a
bar-raiser asks. This module says when a concept is one of those
(``applies``), what the primer must add (``PRIMER_EXTRA``), and makes one
question a STAR question (``ensure_question``). The learner's own stories
live in ``workgraph agents career stories`` (drill: ``... stories drill``).
"""

from __future__ import annotations

import re
from typing import Any

_INCIDENT = re.compile(
    r"\b(incident|outage|post[\s-]?mortem|on[\s-]?call|sev[\s-]?\d|"
    r"root[\s-]cause|rca|blameless|war[\s-]?room|escalation|star\b|"
    r"behaviou?ral|bar[\s-]?raiser|leadership principle)",
    re.I,
)
_ASKS_STAR = re.compile(
    r"\bSTAR\b|tell (me|us) about a time|walk (me|us) through", re.I
)

DRILL = "workgraph agents career stories drill"

PRIMER_EXTRA = """
This concept comes up in behavioural and incident rounds. Add one more section:
- "### Tell it in an interview (STAR)": how to tell a real incident about it as
  **Situation** (system, scale, impact on users), **Task** (your role and what
  had to be true), **Action** (what YOU did, in order, and why each step),
  **Result** (measured: time to detect, time to recover, users affected) and
  **Learning** (the change that stops it happening again, blameless). Give one
  short worked example clearly marked "Example (not a real incident)", then the
  3 follow-ups a bar-raiser asks ("what would you do differently", "how did you
  know it was fixed", "what did you change so it cannot recur").
"""

QUESTION = (
    "Tell me about a production incident you handled that involved {concept}: "
    "use STAR (Situation, Task, Action, Result) and end with what you changed "
    "so it cannot happen again. What would you do differently?"
)


def applies(concept: str) -> bool:
    return bool(_INCIDENT.search(concept or ""))


def primer_extra(concept: str) -> str:
    return PRIMER_EXTRA if applies(concept) else ""


def ensure_question(
    concept: str, questions: list[dict[str, Any]], levels: tuple[str, ...]
) -> list[dict[str, Any]]:
    """The last question is a STAR question when the concept needs one and no
    question asks for a story yet (the count of questions never changes)."""
    if not applies(concept) or not questions:
        return questions
    if any(_ASKS_STAR.search(str(q.get("q") or "")) for q in questions):
        return questions
    out = [dict(q) for q in questions]
    out[-1] = {
        **out[-1],
        "q": QUESTION.format(concept=concept.split(":")[0].strip()),
        "level": levels[-1] if levels else out[-1].get("level", "senior"),
        "star": True,
    }
    return out


def drill_line(pack: dict[str, Any]) -> str:
    """One line under an incident pack: practise it with your own story."""
    if not applies(str(pack.get("concept") or "")):
        return ""
    return f"Practise this with your own incident: `{DRILL}`."
