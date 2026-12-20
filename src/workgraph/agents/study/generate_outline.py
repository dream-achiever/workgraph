# SPDX-License-Identifier: Apache-2.0
"""Outline a study pack: the outline prompt, its schema and question shapes, and
the gate on its questions.

Split out of :mod:`workgraph.agents.study.generate` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

from typing import Any

from workgraph.agents.hub.curriculum import Pick
from workgraph.agents.hub.llm import (
    MODEL_ERRORS,
    Chat,
    _json_call,
)
from workgraph.agents.study import questions as qgate
from workgraph.agents.study import star
from workgraph.agents.study.check import (
    _CRITIQUE as _CRITIQUE,
)
from workgraph.agents.study.check import (
    REVIEW as REVIEW,
)
from workgraph.agents.study.check import (
    REVIEW_SCHEMA as REVIEW_SCHEMA,
)
from workgraph.agents.study.check import (
    REVIEW_TOKENS as REVIEW_TOKENS,
)
from workgraph.agents.study.check import (
    REVISE as REVISE,
)
from workgraph.agents.study.check import (
    VERIFY as VERIFY,
)
from workgraph.agents.study.check import (
    VERIFY_SCHEMA as VERIFY_SCHEMA,
)
from workgraph.agents.study.check import (
    Panel as Panel,
)
from workgraph.agents.study.check import (
    Reviewers as Reviewers,
)
from workgraph.agents.study.check import (
    _issues as _issues,
)
from workgraph.agents.study.check import (
    _panel as _panel,
)
from workgraph.agents.study.check import (
    _review as _review,
)
from workgraph.agents.study.check import (
    _tally as _tally,
)
from workgraph.agents.study.check import (
    _tldr as _tldr,
)
from workgraph.agents.study.check import (
    check_answer as check_answer,
)
from workgraph.agents.study.check import (
    check_label as check_label,
)
from workgraph.agents.study.check import (
    confirm as confirm,
)
from workgraph.agents.study.check import (
    disagree as disagree,
)
from workgraph.agents.study.check import (
    flagged as flagged,
)
from workgraph.agents.study.check import (
    judge_tokens as judge_tokens,
)
from workgraph.agents.study.check import (
    missing_points as missing_points,
)
from workgraph.agents.study.check import (
    open_points as open_points,
)
from workgraph.agents.study.check import (
    panel_review as panel_review,
)
from workgraph.agents.study.check import (
    reviewable as reviewable,
)
from workgraph.agents.study.check import (
    sources as sources,
)
from workgraph.agents.study.check import (
    unconfirmed as unconfirmed,
)

LEVELS = ("basic", "intermediate", "senior", "staff")


SYSTEM = (
    "You are a staff-level engineer and interviewer at a top product company. You "
    "prepare a candidate for {title} interviews ({focus}). You are precise, concrete "
    "and practical: real numbers, real systems, real trade-offs. Never invent APIs, "
    "papers or product features; say 'it depends' only with the deciding factors. "
    "Teach the state of practice as of today's date (given above): prefer what is "
    "current over what was, and flag anything that may have changed since your "
    "training data rather than presenting it as settled."
)


SHAPES = """Picture shapes (choose the one that shows the idea best):
- flow: how parts connect or data moves
  {"kind":"flow","nodes":[{"id","label"}],"edges":[{"from","to","label"}]}
- sequence: who calls whom, in order
  {"kind":"sequence","actors":[...],"messages":[{"from","to","label"}]}
- state: a lifecycle or protocol
  {"kind":"state","start":"...","states":[...],
   "transitions":[{"from","to","label"}]}
- tree: a hierarchy or decision tree
  {"kind":"tree","root":"...","children":[{"label":"...","children":[...]}]}
- layers: a stack, top layer first
  {"kind":"layers","layers":[{"label","note"}]}
- timeline: phases or history in order
  {"kind":"timeline","events":[{"at","label"}]}
- chart: real numbers side by side (latency, size, cost); values are numbers,
  only well-known or sourced figures
  {"kind":"chart","unit":"ms","bars":[{"label","value"}]}
- table: a comparison
  {"kind":"table","columns":[...],"rows":[[...]]}
- class: low-level design
  {"kind":"class","classes":[{"name","stereotype","fields":[...],"methods":[...]}],
   "relations":[{"from","to","kind":"inherits|implements|has|uses","label"}]}
"""


_SHAPES = SHAPES.replace("{", "{{").replace("}", "}}")


OUTLINE = """Concept of the day: {concept}

Write the study outline as one JSON object and nothing else:
{{
 "title": "short concept title",
 "depth": "fundamentals|core|advanced",
 "one_liner": "one plain sentence: what it does and which problem it removes",
 "why_it_matters": "2-3 short sentences: where it shows up in systems and interviews",
 "key_points": ["5 rules of thumb, each a cause and its effect, under 20 words"],
 "diagram": {{"kind": "flow", "nodes": [{{"id": "a", "label": "under 4 words"}}],
              "edges": [{{"from": "a", "to": "b", "label": "under 4 words"}}]}},
 "comparison": {{"kind": "table",
                "columns": ["Option", "Strength", "Weakness", "Use when"],
                "rows": [["...", "...", "...", "..."]]}},
 "visuals": [{{"title": "what this picture shows", "kind": "state", "...": "..."}}],
 "pitfalls": ["3 mistakes candidates make"],
 "questions": [{{"q": "interview question",
                "level": "basic|intermediate|senior|staff"}}]
}}
Rules: "depth" is fundamentals for a first chapter or a building block a
beginner meets first, advanced for a design or a hard trade-off, else core.
Exactly {n} questions ordered simplest first, at the concept's own level:
fundamentals asks only basic and intermediate questions, core up to senior,
advanced up to staff. Mix theory, design, debugging and trade-off questions the
way real {title} loops ask them. Test understanding, not recall: at most one
"what is X" question and no "list"/"name"/"define" questions; the others give a
concrete scenario (numbers, a failure, a constraint) and ask to predict, decide,
debug or justify, so a memorised definition cannot answer them. The
diagram has 4 to 9 nodes and shows how the concept works (it may use any shape
below that fits better than flow). The comparison table has 3 to 5 rows
comparing the concept with its alternatives (or its variants). "visuals" holds
0 to 2 more pictures, each a shape the main diagram does not use, only when it
teaches something the text cannot: real numbers as a chart, a lifecycle as a
state machine, an order of phases as a timeline, a stack as layers.
""" + _SHAPES + """{extra}"""


# Structured output allows ONLY the listed properties: every field the pack
# uses must be here, or the model is never allowed to write it (packs from
# 2026-11-22 on had no summary, key points, diagram or comparison).
OUTLINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "depth": {"type": "string"},
        "one_liner": {"type": "string"},
        "why_it_matters": {"type": "string"},
        "key_points": {"type": "array", "items": {"type": "string"}},
        "diagram": {"type": "object"},
        "comparison": {"type": "object"},
        "visuals": {"type": "array", "items": {"type": "object"}},
        "pitfalls": {"type": "array", "items": {"type": "string"}},
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"q": {"type": "string"}, "level": {"type": "string"}},
                "required": ["q", "level"],
            },
        },
    },
    "required": [
        "title",
        "one_liner",
        "why_it_matters",
        "key_points",
        "diagram",
        "comparison",
        "pitfalls",
        "questions",
    ],
}


GROUNDED = (
    "\nBase the key points, the diagram, the visuals and the comparison on the "
    "reference passages where they cover them (their steps, names and numbers); "
    "a chart uses only numbers a passage gives or that are well known.\n"
)


MAX_VISUALS = 2


def outline(
    chat: Chat,
    writer: str,
    pick: Pick,
    n: int,
    extra: str = "",
    passages: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """The pack's outline; ``passages`` (the concept's reference passages)
    ground its key points and pictures, not only the answers."""
    from workgraph.agents.study import refs

    system = SYSTEM.format(title=pick.role.title, focus=pick.role.focus)
    evidence = refs.block(passages or [])
    data = _json_call(
        chat,
        writer,
        system,
        OUTLINE.format(
            concept=pick.concept,
            n=n,
            title=pick.role.title,
            extra=extra + evidence + (GROUNDED if evidence else ""),
        ),
        3000,
        OUTLINE_SCHEMA,
    )
    raw = data.get("visuals")
    shown = (
        [v for v in raw if isinstance(v, dict) and v.get("kind")]
        if (isinstance(raw, list))
        else []
    )
    data["visuals"] = shown[:MAX_VISUALS]
    questions = [
        q
        for q in data.get("questions") or []
        if isinstance(q, dict) and isinstance(q.get("q"), str) and q["q"].strip()
    ]
    if len(questions) < 3:
        raise ValueError(f"outline for {pick.concept!r} has {len(questions)} questions")
    for q in questions:
        q["level"] = q.get("level") if q.get("level") in LEVELS else "intermediate"
    depth = qgate.depth_of(data.get("depth"), pick.concept, pick.source)
    if pick.tier:  # foundation first: no deeper than the role's ladder tier
        from workgraph.agents.study import ladder

        depth = ladder.capped(depth, pick.tier)
        data["tier"] = pick.tier
    data["depth"] = depth
    data["questions"] = star.ensure_question(
        pick.concept,
        _gate_questions(chat, writer, system, pick.concept, questions[:n], depth),
        qgate.allowed(depth),
    )
    data["title"] = str(data.get("title") or pick.concept)
    return data


def _gate_questions(
    chat: Chat,
    writer: str,
    system: str,
    concept: str,
    questions: list[dict[str, Any]],
    depth: str,
) -> list[dict[str, Any]]:
    """Recall and over-level questions get one rewrite, then a fix without a
    model (``questions.settle``), so a day never asks to recite a list; when
    all then sit at one level the writer is asked once for a real first
    (basic) or last question (``questions.climb``), never only relabelled."""
    bad = qgate.problems(questions, depth)
    if bad:
        try:
            reply = _json_call(
                chat,
                writer,
                system,
                qgate.rewrite_prompt(concept, questions, bad, depth),
                800,
                qgate.REWRITE_SCHEMA,
            )
            questions = qgate.apply_rewrite(questions, bad, reply)
        except MODEL_ERRORS:
            pass
    out = qgate.settle(questions, depth)
    step = qgate.climb(out, depth)
    if step:
        try:
            reply = _json_call(
                chat,
                writer,
                system,
                qgate.rewrite_prompt(concept, out, {step[0]: step[2]}, depth),
                800,
                qgate.REWRITE_SCHEMA,
            )
            out = qgate.take_climb(out, step, reply)
        except MODEL_ERRORS:
            pass
    return out
