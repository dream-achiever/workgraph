# SPDX-License-Identifier: Apache-2.0
"""Rehearse the offer call before it happens (``career offer rehearse``).

Most offers are lost or left low in one sentence: saying your current pay,
accepting the first "this is our best", or agreeing to sign today. The
recruiter's usual lines (``LINES``) come one at a time; each answer is
checked for the known mistakes (``bad``) and for the move that works
(``good``), and the script from ``offer.script`` is shown as the model
answer. Pure rules, no model: the mistakes are well known and fixed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Line:
    key: str
    says: str
    bad: tuple[tuple[str, str], ...]  # (pattern, why it costs you)
    good: tuple[tuple[str, str], ...]  # (pattern, the move); one is enough


_NUM = r"\d[\d,.]*\s*(?:k|l|lpa|lakhs?|cr|crore|m|million)?"
_CURRENT = (
    rf"\b(i (currently )?(make|earn|get|draw)|current(ly)?\b.{{0,40}}{_NUM}|"
    r"my (ctc|salary|package) is)"
)
_WORTH = (
    r"\b(role|position|level) (is )?worth|market|competing|other offers?|"
    r"band for|range for"
)
_OUTSIDE = (
    r"joining|sign[- ]?on|equity|stock|rsu|level|title|review (in|after)|"
    r"relocation|start date"
)
_GIVE_IN = r"^\s*(yes|ok(ay)?|sure|i accept|deal)\b|\b(today|right now|immediately)\b"
_LATER = (
    r"\b(by|until|on) (mon|tue|wed|thu|fri|sat|sun|next week|\d)|"
    r"\b(few|couple of|two|three|\d+) (more )?(days|business days)\b|"
    r"in writing|written offer"
)
_CONDITIONAL = (
    r"\bif\b.*\b(writing|written|numbers|offer letter)|"
    r"once i (see|have|get)|conditional"
)
_EVIDENCE = r"\b(offer|impact|scope|level|saved|led|owned|delivered|incident|\d+%)"

LINES: tuple[Line, ...] = (
    Line(
        "current-pay",
        "Before we go further, what are you earning today, and what do you expect?",
        ((_CURRENT, "you named your current pay: the offer anchors on it"),),
        ((_WORTH, "turn it to what the role is worth and your other offers"),),
    ),
    Line(
        "best-offer",
        "This is the best we can do; the band is fixed.",
        (
            (
                r"^\s*(ok(ay)?|fine|sure|that works|i accept|deal)\b",
                "you accepted at the first 'no'",
            ),
        ),
        (
            (
                _OUTSIDE,
                "ask for what is outside the band: joining bonus, equity, level, "
                "an early review",
            ),
        ),
    ),
    Line(
        "deadline",
        "We need your answer by Friday, otherwise we move to the next candidate.",
        ((_GIVE_IN, "you let the deadline decide for you"),),
        ((_LATER, "ask for a specific later date, and the offer in writing"),),
    ),
    Line(
        "match",
        "If we match your other offer, will you sign today?",
        (
            (
                r"^\s*(yes|definitely|of course|absolutely)\b[.!]?\s*$",
                "an unconditional yes gives away your leverage",
            ),
        ),
        ((_CONDITIONAL, "a conditional yes: once the numbers are in writing"),),
    ),
    Line(
        "justify",
        "Why should we pay you above the band?",
        (
            (
                r"\b(i need|my (rent|loan|emi|family)|personal reasons?)\b",
                "personal need is not a reason for them to pay",
            ),
        ),
        (
            (
                _EVIDENCE,
                "evidence: a competing offer, or impact at the level they hire for",
            ),
        ),
    ),
)


def check(line: Line, answer: str) -> dict[str, Any]:
    """``{"ok": bool, "issues": [...], "moves": [...]}`` for one answer."""
    low = answer.lower().strip()
    issues = [why for rx, why in line.bad if re.search(rx, low, re.I | re.M)]
    hits = [why for rx, why in line.good if re.search(rx, low, re.I | re.M)]
    missing = [] if hits else [line.good[0][1]]
    return {
        "ok": not issues and bool(hits),
        "issues": issues,
        "moves": hits,
        "missing": missing,
    }


def score(results: list[dict[str, Any]]) -> float:
    return (
        round(10 * sum(r["ok"] for r in results) / len(results), 1) if results else 0.0
    )
