# SPDX-License-Identifier: Apache-2.0
"""Drill a public postmortem as if you were on call (ADR-0093 §9).

The interviewer asks you to walk through the incident in STAR, then asks
the follow-ups every incident round asks: detection, mitigation, root
cause, what changed after, the numbers. Without a model the follow-ups are
these templates and only the STAR shape (``stories_star.star_score``) and
a keyword checklist are scored; with local judges the drill is graded on
the behavioural rubric (``mock.grade``) like a story drill. Each practised
incident becomes a review card in the ``postmortems`` deck (same card shape
as ``study.siteindex_star.card``), added with ``srs.add_pack``.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from workgraph.agents.career import postmortems as pm
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks, stories_star
from workgraph.state import write_text_atomic

QUESTION = (
    "You were the on-call engineer for this incident. Walk me through it in STAR."
)
FOLLOWUPS: tuple[tuple[str, str], ...] = (
    ("detection", "How was it detected, and how long until someone was paged?"),
    ("mitigation", "What did you do first to stop the bleeding, and why that?"),
    ("root_cause", "What was the root cause, and how did you prove it?"),
    ("after", "What did you change after the incident so it cannot recur?"),
    ("numbers", "Give me the numbers: duration, users or requests hit, time to "
     "mitigate."),
)  # fmt: skip
CHECK: dict[str, re.Pattern[str]] = {
    "detection": re.compile(r"alert|page[ds]?|monitor|dashboard|detect|noticed|"
                            r"error rate|on-?call", re.I),
    "mitigation": re.compile(r"roll(?:ed)? ?back|revert|fail(?:ed)? ?over|disabl|"
                             r"drain|scal|mitigat|restart|block", re.I),
    "root_cause": re.compile(r"root cause|because|caused by|due to", re.I),
    "after": re.compile(r"added|changed|prevent|guardrail|validat|canary|staged|"
                        r"action item|alert on", re.I),
    "numbers": re.compile(r"\d"),
}  # fmt: skip
DECK = "postmortems"
DECK_KEY = f"deck:{DECK}"
Ask = Callable[[str], str]


def checklist(text: str) -> dict[str, bool]:
    return {k: bool(rx.search(text)) for k, rx in CHECK.items()}


def run(
    e: pm.Entry, ask: Ask, say: Callable[[str], None], followups: int = 5
) -> dict[str, Any]:
    """Ask the question and the follow-ups; return turns and scores."""
    say(f"\n{e.company} ({e.category})\n{e.summary}\n{e.url}\n\nQ: {QUESTION}")
    answer = ask("Your answer (empty line ends):")
    turns = [{"who": "interviewer", "text": QUESTION}]
    if not answer.strip():
        return {"turns": turns, "answer": ""}
    turns.append({"who": "candidate", "text": answer})
    for _key, q in FOLLOWUPS[: max(0, followups)]:
        say(f"\nInterviewer: {q}")
        reply = ask("Your answer:")
        if not reply.strip():
            break
        turns += [
            {"who": "interviewer", "text": q},
            {"who": "candidate", "text": reply},
        ]
    said = " ".join(t["text"] for t in turns if t["who"] == "candidate")
    cov = checklist(said)
    return {
        "turns": turns,
        "answer": answer,
        "star": stories_star.star_score(answer),
        "checklist": cov,
        "score": round(10 * sum(cov.values()) / len(cov), 1),
    }


def card(e: pm.Entry) -> dict[str, Any]:
    star_card = feature_hooks.load("study.siteindex_star").card

    outline: dict[str, list[str]] = {
        "situation": [e.summary], "task": [], "action": [], "result": [],
        "cause": [],
    }  # fmt: skip
    return cast(
        "dict[str, Any]",
        star_card(f"{e.company}: {e.summary[:80]}", e.url, outline)
        | {"postmortem": e.key},
    )


def _deck_path(paths: HubPaths) -> Path:
    from workgraph.agents.hub.study_config import study_dir

    return study_dir(paths) / "decks" / f"{DECK}.json"


def add_card(paths: HubPaths, e: pm.Entry, day: dt.date) -> int:
    """The incident as a review card (once); its number in the deck."""
    srs = feature_hooks.load("study.srs")

    path = _deck_path(paths)
    try:
        deck = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        deck = {}
    if not isinstance(deck.get("questions"), list):
        deck = {"title": "Public postmortems", "questions": []}
    for n, q in enumerate(deck["questions"], 1):
        if q.get("postmortem") == e.key:
            return n
    deck["questions"].append(card(e) | {"day": day.isoformat()})
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(deck, indent=1, ensure_ascii=False) + "\n")
    state = srs.load(paths)
    srs.add_pack(state, DECK_KEY, len(deck["questions"]), day)
    srs.save(paths, state)
    return len(deck["questions"])


def record(
    paths: HubPaths, e: pm.Entry, got: dict[str, Any], day: dt.date
) -> dict[str, Any]:
    data = pm.practice(paths)
    row = data["done"].setdefault(e.key, {"drills": 0})
    row.update(
        drills=int(row.get("drills", 0)) + 1,
        last=day.isoformat(),
        last_score=got.get("score"),
        company=e.company,
        category=e.category,
        card=add_card(paths, e, day),
    )
    pm.save_practice(paths, data)
    return dict(row)
