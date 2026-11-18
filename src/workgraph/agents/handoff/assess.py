# SPDX-License-Identifier: Apache-2.0
"""Turn transcript signals into a level: ``ok``, ``warn`` or ``handoff``."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from workgraph.agents.handoff.transcript import Stats

# A correction is the developer saying the agent got it wrong. Talking *about*
# hallucination ("make sure you don't hallucinate") is not one.
CORRECTION_RE = re.compile(
    r"\b(wrong|incorrect|not what i (asked|meant)|you (said|missed|forgot|ignored)|"
    r"still (not|broken|failing)|"
    r"you(?:'re| are)? (?:wrong|hallucinat\w*|making (?:it|this|things) up)|"
    r"doesn'?t work|didn'?t work|that'?s not (?:right|true|correct|what)|again\?)",
    re.I,
)

LEVELS = ("ok", "warn", "handoff")


@dataclass
class Assessment:
    level: str
    reasons: list[str] = field(default_factory=list)
    tokens: int = 0
    window: int = 0
    pct: int = 0
    turns: int = 0
    session: str = ""
    model: str = ""

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def window_for(model: str, peak: int, cfg: dict[str, Any]) -> int:
    for prefix, size in cfg["windows"].items():
        if model.startswith(prefix):
            return int(size)
    default = int(cfg["default_window"])
    return 1_000_000 if peak > default else default


def hours(a: str | None, b: str | None) -> float:
    if not a or not b:
        return 0.0
    try:
        start = dt.datetime.fromisoformat(a.replace("Z", "+00:00"))
        end = dt.datetime.fromisoformat(b.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return round((end - start).total_seconds() / 3600, 1)


def assess(s: Stats, cfg: dict[str, Any]) -> Assessment:
    win = window_for(s.model, s.peak, cfg)
    pct = round(100 * s.tokens / win) if win else 0
    turns = len(s.prompts)
    streak = 0
    for err in reversed(s.errors):
        if not err:
            break
        streak += 1
    corrections = sum(bool(CORRECTION_RE.search(p)) for p in s.prompts[-3:])
    age = hours(s.first, s.last)
    handoff: list[str] = []
    warn: list[str] = []

    def rank(value: float, warn_at: float, hand_at: float, text: str) -> None:
        if value >= hand_at:
            handoff.append(text)
        elif value >= warn_at:
            warn.append(text)

    rank(
        s.tokens,
        cfg["warn_tokens"],
        cfg["handoff_tokens"],
        f"{s.tokens // 1000}k tokens in context",
    )
    rank(pct, cfg["warn_pct"], cfg["handoff_pct"], f"{pct}% of {win // 1000}k window")
    if s.compactions:
        handoff.append(f"compacted {s.compactions}x (earlier detail is lossy)")
    rank(turns, cfg["warn_turns"], cfg["handoff_turns"], f"{turns} prompts")
    if age >= cfg["warn_hours"]:
        warn.append(f"{age} h old")
    if streak >= cfg["error_streak"]:
        warn.append(f"{streak} tool errors in a row")
    if corrections >= cfg["corrections_handoff"]:
        handoff.append(
            f"developer corrected the agent in {corrections} of the last 3 prompts"
        )
    elif corrections:
        warn.append("developer corrected the agent recently")
    level = "handoff" if handoff else "warn" if warn else "ok"
    return Assessment(
        level, handoff + warn, s.tokens, win, pct, turns, s.session, s.model
    )
