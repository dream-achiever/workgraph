# SPDX-License-Identifier: Apache-2.0
"""Questions that make the learner think, at the concept's own level.

A day's questions are the part the learner actually practises, so they decide
whether a concept is understood or only memorised. Local models drift from the
outline prompt in two ways seen in real packs:

- recall questions ("What are the three mandatory elements of X?", "List the
  components of Y"): a memorised list answers them, nothing is reasoned;
- a level ladder that ignores the concept: a "hello world" chapter got
  staff-level questions about binary size in microservices, which the learner
  cannot reason about yet, so they get read and forgotten.

:func:`problems` is a deterministic gate over the outline's questions. The
outline gets one rewrite of just the failing questions (:data:`REWRITE`); what
still fails is fixed without a model (:func:`settle`): at most one recall
question is kept, questions above the concept's level are dropped while at
least three remain, else their level is lowered, and the rest are ordered
simplest first.
"""

from __future__ import annotations

import re
from typing import Any

LEVELS = ("basic", "intermediate", "senior", "staff")
DEPTHS = ("fundamentals", "core", "advanced")
# Highest question level a concept of each depth may ask.
CAP = {"fundamentals": "intermediate", "core": "senior", "advanced": "staff"}
MIN_QUESTIONS = 3
MAX_RECALL = 1

# A first chapter or a basics day: the learner meets the concept here.
_FUNDAMENTAL = re.compile(
    r"\b(hello[ ,-]*world|basics?|fundamentals?|introduction|intro to|"
    r"getting started|first steps?|beginners?|primer|101|syntax|setup|"
    r"installing|installation)\b",
    re.I,
)
# Asks for a definition or a list whatever the rest of the question says.
_ALWAYS_RECALL = re.compile(
    r"^\s*(list|enumerate|define|name (the|all|three|two|four|five|some)\b|"
    r"what (is|are) (meant by|the definition)|what do you (mean|understand) by|"
    r"give (the|a) definition)\b",
    re.I,
)
# Asks for a fact or a list unless a scenario turns it into reasoning.
_SOFT_RECALL = re.compile(
    r"^\s*(what (is|are|was|were)\b|which (is|are)\b|explain what\b|"
    r"describe (the )?(main |key |basic )?(components|parts|elements|features|"
    r"types|steps|layers)\b)",
    re.I,
)
# Words that put the learner in a situation: predict, decide, debug, justify.
_SCENARIO = re.compile(
    r"\d|\b(if|when|suppose|imagine|during|after|before|you|your|team|users?|"
    r"production|fails?|failing|breaks?|crash\w*|happens?|would|should|why|"
    r"instead|trade-?offs?|choose|pick|compare|versus|vs)\b",
    re.I,
)


def is_recall(question: str) -> bool:
    """True when a memorised definition or list answers ``question``."""
    if _ALWAYS_RECALL.search(question):
        return True
    return bool(_SOFT_RECALL.search(question)) and not _SCENARIO.search(question)


def depth_of(model_depth: Any, concept: str, source: str) -> str:
    """The concept's depth: a basics day is always fundamentals, then the
    outline's own answer, then the concept name, else advanced (no cap)."""
    if source == "basics":
        return "fundamentals"
    if isinstance(model_depth, str) and model_depth.strip().lower() in DEPTHS:
        return model_depth.strip().lower()
    return "fundamentals" if _FUNDAMENTAL.search(concept) else "advanced"


def allowed(depth: str) -> tuple[str, ...]:
    return LEVELS[: LEVELS.index(CAP.get(depth, "staff")) + 1]


def problems(
    questions: list[dict[str, Any]], depth: str, ladder: bool = True
) -> dict[int, str]:
    """Index -> why that question fails; the first recall question is allowed.

    ``ladder``: questions all at one level are flagged too (the first asked
    simpler, the last harder), so a day climbs from the base to an interview
    follow-up instead of five questions of one difficulty."""
    ok = allowed(depth)
    out: dict[int, str] = {}
    recalls = 0
    for i, q in enumerate(questions):
        text = str(q.get("q") or "")
        if q.get("level") not in ok:
            out[i] = (
                f"level {q.get('level')} is above this {depth} concept "
                f"(use {' or '.join(ok)}); ask what a learner at that level "
                "can reason about"
            )
        elif is_recall(text):
            recalls += 1
            if recalls > MAX_RECALL:
                out[i] = (
                    "a memorised definition or list answers it; give a concrete "
                    "situation and ask to predict, decide, debug or justify"
                )
    levels = {q.get("level") for q in questions}
    if ladder and len(questions) >= MIN_QUESTIONS and len(levels) == 1:
        at = next(iter(levels))
        if at in ok and ok.index(at) > 0:
            out.setdefault(
                0,
                f"all questions are {at}: make this one {ok[0]}, the base a "
                "learner needs before the others",
            )
        elif at in ok and ok.index(at) < len(ok) - 1:
            out.setdefault(
                len(questions) - 1,
                f"all questions are {at}: make this one {ok[ok.index(at) + 1]}, "
                "the interviewer's follow-up with a trade-off",
            )
    return out


REWRITE = """These study questions about {concept} break the rules:
{bad}

Write one replacement for each, in the same order, as JSON and nothing else:
{{"questions": [{{"q": "replacement question", "level": "{levels}"}}]}}
Rules: the concept is {depth}, so every level is one of: {levels}. Each
question gives a concrete situation (a small example, a failure, a constraint,
real numbers) and asks the learner to predict what happens, decide, debug, or
explain why. A memorised definition or list must not be enough to answer it.
"""

REWRITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"q": {"type": "string"}, "level": {"type": "string"}},
                "required": ["q", "level"],
            },
        }
    },
    "required": ["questions"],
}


def rewrite_prompt(
    concept: str, questions: list[dict[str, Any]], bad: dict[int, str], depth: str
) -> str:
    lines = [f'- "{questions[i]["q"]}" ({why})' for i, why in sorted(bad.items())]
    return REWRITE.format(
        concept=concept,
        bad="\n".join(lines),
        depth=depth,
        levels="|".join(allowed(depth)),
    )


def apply_rewrite(
    questions: list[dict[str, Any]], bad: dict[int, str], reply: dict[str, Any]
) -> list[dict[str, Any]]:
    """Put each usable replacement where its failing question was."""
    new = [
        q
        for q in reply.get("questions") or []
        if isinstance(q, dict) and isinstance(q.get("q"), str) and q["q"].strip()
    ]
    out = [dict(q) for q in questions]
    for i, repl in zip(sorted(bad), new, strict=False):
        out[i] = {**out[i], "q": repl["q"].strip(), "level": repl.get("level")}
    return out


def climb(questions: list[dict[str, Any]], depth: str) -> tuple[int, str, str] | None:
    """``(index, level, why)`` of the one question to ask again so the day
    climbs (all questions at one level), else None. ``settle`` lowers every
    too-hard question of a fundamentals day to intermediate, so all five
    ended up there and the pack gate's ladder failed (2026-12-02, 12-10)."""
    flat = problems(questions, depth, ladder=False)
    for i, why in problems(questions, depth).items():
        if flat.get(i) != why:
            ok = allowed(depth)
            at = ok.index(str(questions[i].get("level")))
            return i, ok[0] if i == 0 else ok[min(at + 1, len(ok) - 1)], why
    return None


def take_climb(
    questions: list[dict[str, Any]], step: tuple[int, str, str], reply: dict[str, Any]
) -> list[dict[str, Any]]:
    """The writer's new question at ``step``'s level put in its place, ordered
    simplest first; ``questions`` unchanged when the reply has none at that
    level or only a recall one (never a relabel)."""
    i, level, _ = step
    for q in reply.get("questions") or []:
        text = str(q.get("q") or "").strip() if isinstance(q, dict) else ""
        if text and q.get("level") == level and not is_recall(text):
            out = [dict(x) for x in questions]
            out[i] = {**out[i], "q": text, "level": level}
            return sorted(out, key=lambda x: LEVELS.index(x["level"]))
    return questions


def settle(questions: list[dict[str, Any]], depth: str) -> list[dict[str, Any]]:
    """Fix what the gate still finds without a model, then order by level."""
    ok = allowed(depth)
    out = [dict(q) for q in questions]
    # Recall questions go first: a too-high level can be lowered, a question
    # that only asks to recite cannot be fixed without a model.
    for recall_pass in (True, False):
        for i in sorted(problems(out, depth, ladder=False), reverse=True):
            if (out[i].get("level") in ok) != recall_pass:
                continue
            if len(out) > MIN_QUESTIONS:
                del out[i]
            elif out[i].get("level") not in ok:
                out[i]["level"] = ok[-1]
    for q in out:
        if q.get("level") not in ok:  # an unknown level, not a too-high one
            q["level"] = "intermediate" if "intermediate" in ok else ok[-1]
    return sorted(out, key=lambda q: LEVELS.index(q["level"]))
