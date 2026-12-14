# SPDX-License-Identifier: Apache-2.0
"""Write one day's study pack with local models.

1. writer  -> outline JSON: summary, key points, diagram, comparison, questions
   (then the "basics first" primer and the two-minute core, ``understand.py``)
2. writer  -> a full Markdown answer per question (+ an optional diagram block)
3. panel   -> JSON verdict per answer: factual issues and a one-line TL;DR.
   The first ``Panel.first`` reviewers check; the rest are asked only when
   those disagree (one finds problems, another finds none).
4. judge   -> checks each reviewer claim; only claims the judge accepts count.
   The judge is a model that wrote neither the answer nor the claims
   (``Panel.judge``); the writer judges only when nothing else is installed.
5. writer  -> one revision with the confirmed issues; the reviewers check it
   again and the revision is kept only when it has fewer confirmed errors
   (a weak or wrong reviewer can never make an answer worse)

Steps 3-5 are ``check.py``; ``Chat`` and the JSON helpers are ``llm.py``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from workgraph import featurelog
from workgraph.agents.study import questions as qgate
from workgraph.agents.study import star

# The check pipeline and the model-call basics live in their own modules;
# they are re-exported here so ``generate.X`` keeps working for every caller.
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
from workgraph.agents.study.curriculum import Pick, Role
from workgraph.agents.study.llm import (
    _FENCE as _FENCE,
)
from workgraph.agents.study.llm import (
    MODEL_ERRORS,
    strs,
)
from workgraph.agents.study.llm import (
    Chat as Chat,
)
from workgraph.agents.study.llm import (
    Log as Log,
)
from workgraph.agents.study.llm import (
    _json_call as _json_call,
)
from workgraph.agents.study.llm import (
    parse_json as parse_json,
)
from workgraph.agents.study.llm import (
    split_answer as split_answer,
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

OUTLINE = (
    """Concept of the day: {concept}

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
"""
    + _SHAPES
    + """{extra}"""
)

ANSWER = (
    """Concept: {concept}
Interview question ({level}): {q}

Write the model answer a strong candidate gives, in Markdown, 300-500 words:
- open with a 1-2 sentence direct answer;
- then "### How it works" (numbered steps; each step says why it is needed,
  i.e. what would break without it);
- then "### Trade-offs" (bullets, with when to choose what, and the reason);
- then "### Example" (a concrete scenario with numbers, or a short
  code/pseudo-code block);
- then "### Follow-ups" (2 follow-up questions an interviewer asks, each with a
  one-line answer).
If a picture helps, end with ONE diagram block in the shape that fits best:
```diagram
{{"kind": "sequence", "actors": ["Client", "Server"],
 "messages": [{{"from": "Client", "to": "Server", "label": "request"}}]}}
```
"""
    + _SHAPES
    + """{extra}"""
)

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

PRIMER = """Concept: {concept}

The learner can program but may not know the basics this concept builds on.
The goal is understanding, not memorising: the learner should be able to
re-invent this concept from the problem. Write so it is easy to follow: plain
words, sentences under 20 words, one idea per sentence, every term and
abbreviation explained where it first appears, and only a few round numbers
that agree with each other. Teach it in Markdown, 300-450 words, with exactly
these sections:
- "### The problem": a concrete situation with real numbers, the naive solution
  a smart beginner would try first, and exactly where and why it breaks.
- "### The idea": how {concept} removes that specific break, in plain words,
  plus one everyday analogy (say where the analogy stops being true).
- "### Prerequisites": 3 to 6 bullets, most basic first, each written as
  "- **Name**: what it is in one or two sentences, and why {concept} needs it".
- "### Mental model": 3-5 numbered steps of what really happens; each step says
  why it is needed (what would go wrong without it); then one tiny worked
  example using real numbers.
- "### Glossary": only the terms the steps above did not explain, as
  "- **Term**: one-line meaning".
- "### Think it through": 3 questions that need reasoning, not recall
  ("what happens if ...", "why not just ...", "what breaks when ..."), each
  followed by the reasoning in one or two sentences.
If a picture helps, end with ONE diagram block in the flow shape
```diagram
{{"kind":"flow","nodes":[{{"id":"a","label":"..."}}],"edges":[{{"from":"a","to":"b","label":"..."}}]}}
```
{extra}"""

PRIMER_Q = "The basics behind {concept}, for someone new to it"

COVERS = """
Today's questions, answered right after these basics:
{questions}
Key points the answers will use:
{points}
Your Prerequisites and Glossary must explain every main or difficult concept
these need, so no answer has to introduce one. The answers will not explain
them again.
"""
MAX_COVER_QUESTIONS = 10


def covers(data: dict[str, Any]) -> str:
    """The outline's questions and key points, for the primer: the basics
    explain every hard concept up front, once (no answer re-explains it)."""
    qs = [str(q.get("q") or "") for q in data.get("questions") or []]
    qs = [q for q in qs if q][:MAX_COVER_QUESTIONS]
    if not qs:
        return ""
    points = strs(data.get("key_points"))[:8]
    return COVERS.format(
        questions="\n".join(f"- {q}" for q in qs),
        points="\n".join(f"- {k}" for k in points) or "- (none)",
    )


BEGINNER = (
    "\nThe learner is new to this topic: it is a prerequisite of harder concepts "
    "they study. Teach it from first principles: define every term on first use, "
    "use an everyday analogy and small examples with real numbers. Only basic and "
    "intermediate questions, simplest first; end with how it is used in the "
    "senior-level concepts that build on it.\n"
)

BEGINNER_LEVELS = qgate.allowed("fundamentals")  # a basics day

REVISIT = """
A REVISIT: the learner studied this concept before and showed these wrong
mental models when answering:
{mistakes}
Build the pack to fix them: the overview names each wrong model and why it
fails, and most questions give a scenario where that wrong model leads to a
wrong decision, so the learner has to reason past it.
"""

PROPOSE = """Past concepts already studied:
{past}

Name ONE new concept that {title} interviews often test ({focus}) and that is not
the same as any past concept. Reply with the concept name only, under 10 words.
"""


def propose(chat: Chat, model: str) -> Callable[[Role, list[str]], str]:
    def _propose(role: Role, past: list[str]) -> str:
        system = SYSTEM.format(title=role.title, focus=role.focus)
        user = PROPOSE.format(
            past="\n".join(f"- {p}" for p in past) or "- (none)",
            title=role.title,
            focus=role.focus,
        )
        lines = chat(model, system, user, 60).strip().splitlines()
        return lines[0] if lines else ""

    return _propose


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


def _write(chat: Chat, writer: str, system: str, user: str, tokens: int) -> str:
    """The writer's reply; asked once more when it comes back empty or cut off
    inside its reasoning (nothing left after the thinking), and an error when
    it is still not an answer, so no empty answer is ever stored."""
    for _ in range(2):
        text = chat(writer, system, user, tokens)
        if split_answer(text)[0].strip():
            return text
    raise ValueError(f"{writer} gave no usable answer (empty or cut off)")


def answer(
    chat: Chat,
    writer: str,
    reviewer: Reviewers,
    pick: Pick,
    q: dict[str, Any],
    log: Log,
    extra: str = "",
    context: str = "",
    passages: list[dict[str, str]] | None = None,
    claim_evidence: Callable[[str], list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """Write one answer and check it; ``passages`` are its reference passages
    (``refs.passages``): the writer cites them and the judge checks with them."""
    from workgraph.agents.study import refs

    system = SYSTEM.format(title=pick.role.title, focus=pick.role.focus)
    evidence = refs.block(passages or [])
    cite = refs.CITE if evidence else ""
    text = _write(
        chat,
        writer,
        system,
        ANSWER.format(
            concept=pick.concept,
            level=q["level"],
            q=q["q"],
            extra=extra + evidence + cite,
        ),
        1400,
    )
    body, spec = split_answer(text)
    out: dict[str, Any] = {"q": q["q"], "level": q["level"]}
    if isinstance(q.get("asked"), dict):  # the indexed page that asked it
        out["asked"] = q["asked"]
    out.update(
        check_answer(
            chat, writer, reviewer, system, q["q"], text, log, context,
            evidence=evidence, evidence_meta=refs.meta(passages or []),
            claim_evidence=claim_evidence,
        )
    )  # fmt: skip
    if out.pop("_keep_draft", True):
        out["answer_md"], out["diagram"] = body, spec
    return out


NOTES = """
The developer's own notes on this topic (from their study folder; they may be
incomplete or wrong). Build on them, use the same terms where they are right,
and correct them where they are wrong:
{notes}
"""

CLASS_HINT = """
This is a low-level design topic: use the class shape for the main diagram,
show the key classes, interfaces and relations, and include short Java code.
"""

STAR_HINT = """
This is a behavioural / leadership topic: in "### How it works" give what the
interviewer scores and how they probe; in "### Example" give a STAR story
(Situation, Task, Action, Result with a number) clearly marked as a TEMPLATE
the candidate fills with their own experience. Never invent facts about the
candidate. Use a table diagram (what a strong vs weak answer shows) if a
picture helps.
"""


def hint_for(focus: str) -> str:
    low = focus.lower()
    if "class diagram" in low:
        return CLASS_HINT
    if "behavioural" in low or "behavioral" in low:
        return STAR_HINT
    return ""


NOTES_REVIEW = """Topic: {concept}
Correct reference points (model answer summary):
{summary}

Excerpts from the developer's own notes, each with an id:
{notes}

Find what in THESE NOTES is wrong, outdated or missing for interviews on this
topic. Reply with one JSON object and nothing else:
{{"gaps": [{{"id": "note id", "problem": "what is wrong or missing, short",
            "fix": "the corrected or missing content, 1-3 sentences"}}]}}
At most 6 gaps; only real problems; an empty list is fine.
"""


def notes_block(notes: list[dict[str, Any]], limit: int) -> str:
    parts, used = [], 0
    for i, n in enumerate(notes, 1):
        piece = f"[N{i}] {n['name']} > {n['heading']}\n{n['text'].strip()}"
        if used + len(piece) > limit:
            piece = piece[: max(0, limit - used)]
        if not piece:
            break
        parts.append(piece)
        used += len(piece)
    return "\n\n".join(parts)


def review_notes(
    chat: Chat,
    writer: str,
    pick: Pick,
    pack: dict[str, Any],
    notes: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Gaps and errors in the developer's notes, tied back to file and heading."""
    if not notes:
        return []
    summary = "\n".join(f"- {p}" for p in pack.get("key_points") or [])
    summary += "\n" + "\n".join(
        f"- {q['q']}: {q.get('tldr') or ''}" for q in pack.get("questions") or []
    )
    user = NOTES_REVIEW.format(
        concept=pick.concept, summary=summary, notes=notes_block(notes, 6000)
    )
    try:
        data = _json_call(
            chat, writer, "You are a careful technical editor.", user, 1500
        )
    except MODEL_ERRORS:
        return []
    out = []
    for g in data.get("gaps") or []:
        if not isinstance(g, dict):
            continue
        ref = str(g.get("id", "")).strip().strip("[]").upper().lstrip("N")
        if not (ref.isascii() and ref.isdigit()) or not 1 <= int(ref) <= len(notes):
            continue
        note = notes[int(ref) - 1]
        out.append(
            {
                "file": note["file"],
                "heading": note["heading"],
                "problem": str(g.get("problem") or "").strip(),
                "fix": str(g.get("fix") or "").strip(),
            }
        )
    return [g for g in out if g["problem"]][:6]


def primer(
    chat: Chat,
    writer: str,
    reviewer: Reviewers,
    pick: Pick,
    log: Log,
    extra: str = "",
    context: str = "",
    passages: list[dict[str, str]] | None = None,
    claim_evidence: Callable[[str], list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """The "basics first" section, checked by the same panel as every answer.

    Shaped like an answer (``q``/``answer_md``/``check``) so the renderers and
    ``check_answer`` reuse their code; ``prerequisites`` feeds ``basics.json``.
    """
    from workgraph.agents.study import refs
    from workgraph.agents.study.basics import parse_prereqs

    system = SYSTEM.format(title=pick.role.title, focus=pick.role.focus)
    q = PRIMER_Q.format(concept=pick.concept)
    evidence = refs.block(passages or [])
    cite = refs.CITE if evidence else ""
    text = _write(
        chat,
        writer,
        system,
        PRIMER.format(
            concept=pick.concept,
            extra=star.primer_extra(pick.concept) + extra + evidence + cite,
        ),
        1600,
    )
    body, spec = split_answer(text)
    out: dict[str, Any] = {"q": q, "level": "basic"}
    out.update(
        check_answer(
            chat, writer, reviewer, system, q, text, log, context,
            evidence=evidence, evidence_meta=refs.meta(passages or []),
            claim_evidence=claim_evidence,
        )
    )  # fmt: skip
    if out.pop("_keep_draft", True):
        out["answer_md"], out["diagram"] = body, spec
    out["prerequisites"] = parse_prereqs(out.get("answer_md", ""))
    return out


@featurelog.feature("write-pack")
def build_pack(
    chat: Chat,
    writer: str,
    reviewer: Reviewers,
    pick: Pick,
    n: int,
    log: Log,
    notes: list[dict[str, Any]] | None = None,
    saved: dict[str, Any] | None = None,
    save: Callable[[dict[str, Any]], None] | None = None,
    with_primer: bool = True,
    budget_s: float = 0,
    clock: Callable[[], float] = time.monotonic,
    evidence: Callable[[str], list[dict[str, str]]] | None = None,
    known: str = "",
    asked: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Write the pack; ``saved``/``save`` let a killed run resume.

    ``asked``: questions your indexed pages ask (``index_questions.asked``);
    the outline uses them and each pack question that keeps one links its page.

    ``known``: what earlier packs already explained (``explained.prompt_block``);
    the outline, primer and answers build on it instead of explaining it again.

    ``evidence(question)`` gives the reference passages for one question
    (``refs.passages`` over the concept's cached texts); None = no sources.

    ``save`` gets the outline and the answers so far after every model step;
    passing that dict back as ``saved`` skips the work already done.

    ``budget_s`` (0 = none): when this run falls behind an even share of the
    budget per answer, the remaining answers get one reviewer and no
    escalation (``Panel.lean``), so a pack does not take an hour.
    """
    started = clock()
    notes = notes or []
    progress: dict[str, Any] = dict(saved or {})
    hint = hint_for(pick.role.focus)
    from workgraph.agents.study.fresh import sources_block

    srcs = sources_block(list(pick.sources))  # "" unless a fresh concept
    hint = hint + srcs + (BEGINNER if pick.source == "basics" else "") + known
    if pick.notes:  # a revisit: aim the pack at the learner's own mistakes
        hint += REVISIT.format(mistakes="\n".join(f"- {m}" for m in pick.notes[:5]))
    outline_extra = hint + (
        NOTES.format(notes=notes_block(notes, 5000)) if notes else ""
    )
    answer_extra = hint + (
        NOTES.format(notes=notes_block(notes[:3], 2500)) if notes else ""
    )
    if isinstance(progress.get("outline"), dict):
        data = progress["outline"]
        log(f"outline: {pick.concept} ({pick.role.id}) resumed from the last run")
    else:
        log(
            f"outline: {pick.concept} ({pick.role.id}) with {writer}; "
            f"{len(notes)} note(s)"
        )
        from workgraph.agents.study import index_questions

        data = outline(
            chat, writer, pick, n, outline_extra + index_questions.block(asked or []),
            evidence(pick.concept) if evidence else None,
        )  # fmt: skip
        if asked:
            linked = index_questions.attach(data["questions"], asked)
            log(f"questions from your pages: {linked}/{len(data['questions'])}")
        progress = {"outline": data, "answers": []}
        if save:
            save(progress)
    basics = progress.get("primer")
    basics = basics if isinstance(basics, dict) else None
    if with_primer and basics is None:
        log(f"primer: the basics behind {pick.concept}")
        basics = primer(
            chat, writer, reviewer, pick, log, hint + covers(data), srcs,
            evidence(pick.concept) if evidence else None,
            **({"claim_evidence": evidence} if evidence else {}),
        )  # fmt: skip
        progress["primer"] = basics
        if save:
            save(progress)
    core = progress.get("understand")
    if not isinstance(core, dict):
        from workgraph.agents.study import understand

        log(f"understand: the two-minute core of {pick.concept}")
        core = understand.write(
            chat,
            writer,
            SYSTEM.format(title=pick.role.title, focus=pick.role.focus),
            {
                "concept": pick.concept,
                "title": data.get("title"),
                "one_liner": data.get("one_liner"),
                "why_it_matters": data.get("why_it_matters"),
                "key_points": strs(data.get("key_points")),
                "pitfalls": strs(data.get("pitfalls")),
                **({"primer": basics} if basics else {}),
            },
            log,
            [
                m
                for m in (getattr(reviewer, "judge", ""), *_panel(reviewer))
                if m and m != writer
            ],
        )
        progress["understand"] = core
        if save:
            save(progress)
    from workgraph.agents.study import explained

    # this pack's own basics are read first: the answers build on them
    answer_extra += explained.pack_names(
        {"primer": basics or {}, "understand": core or {}}
    )
    answers: list[dict[str, Any]] = list(progress.get("answers") or [])
    total = len(data["questions"])
    if answers:
        log(f"{len(answers)}/{total} answer(s) kept from the last run")
    start_at = len(answers)
    lean = False
    for i, q in enumerate(data["questions"][start_at:], start_at + 1):
        done = i - 1 - start_at
        todo = total - start_at
        if (
            budget_s
            and not lean
            and isinstance(reviewer, Panel)
            and done
            and clock() - started > budget_s * done / todo
        ):
            lean = True
            reviewer = reviewer.lean()
            log(
                f"  behind the {budget_s / 60:.0f}-min budget: one reviewer, "
                "no escalation for the rest"
            )
        log(f"answer {i}/{total}: {q['q'][:80]}")
        ps = evidence(f"{pick.concept} {q['q']}") if evidence else None
        answers.append(
            answer(
                chat,
                writer,
                reviewer,
                pick,
                q,
                log,
                answer_extra,
                srcs,
                ps,
                **({"claim_evidence": evidence} if evidence else {}),
            )
        )
        progress["answers"] = answers
        if save:
            save(progress)
    from workgraph.agents.study.packs import SCHEMA_VERSION

    pack = {
        "schema_version": SCHEMA_VERSION,
        "concept": pick.concept,
        "role": pick.role.id,
        "role_title": pick.role.title,
        "source": pick.source,
        **({"off_goal": pick.off_goal} if pick.off_goal else {}),
        "title": data["title"],
        **({"depth": data["depth"]} if data.get("depth") else {}),
        **({"tier": data["tier"]} if data.get("tier") else {}),
        "one_liner": str(data.get("one_liner") or (core or {}).get("big_idea") or ""),
        "why_it_matters": str(data.get("why_it_matters") or ""),
        "key_points": strs(data.get("key_points"))[:8],
        "pitfalls": strs(data.get("pitfalls"))[:5],
        "diagram": data.get("diagram"),
        "comparison": data.get("comparison"),
        **({"visuals": data["visuals"]} if data.get("visuals") else {}),
        **({"primer": basics} if basics else {}),
        **({"understand": core} if core else {}),
        "questions": answers,
        "models": {
            "writer": writer,
            "reviewer": (_panel(reviewer) or [""])[0],
            "reviewers": _panel(reviewer),
            "judge": getattr(reviewer, "judge", "") or writer,
        },
        "sources": list(pick.sources),
        "notes": [
            {"file": x["file"], "heading": x["heading"], "score": x.get("score", 0)}
            for x in notes
        ],
    }
    if notes:
        log("reviewing your notes against the pack")
        gaps = review_notes(chat, writer, pick, pack, notes)
        pack["notes_review"] = confirm_gaps(
            chat, reviewer, writer, pick, gaps, notes, log
        )
    return pack


def confirm_gaps(
    chat: Chat,
    reviewer: Reviewers,
    writer: str,
    pick: Pick,
    gaps: list[dict[str, str]],
    notes: list[dict[str, Any]],
    log: Log,
) -> list[dict[str, str]]:
    """Keep only note fixes every other model agrees with (they edit your notes).

    The writer found the gaps; each reviewer in the panel judges them and a
    gap survives only when all of them accept it, because a fix may be applied
    to the developer's notes without a human in the loop.
    """
    judges = [r for r in _panel(reviewer) if r != writer]
    if not gaps or not judges:
        return gaps
    kept = list(gaps)
    for judge in judges:
        claims = [
            f"In {g['heading'] or g['file']}: {g['problem']} Suggested fix: {g['fix']}"
            for g in kept
        ]
        judged = confirm(
            chat,
            judge,
            f"The developer's notes on {pick.concept}",
            notes_block(notes, 6000),
            claims,
            log,
        )
        if judged is None:
            return []  # unchecked fixes never reach the notes
        before = len(kept)
        kept = [g for g, c in zip(kept, claims, strict=True) if c in judged[0]]
        if len(kept) < before:
            log(f"  {before - len(kept)} note fix(es) dropped: {judge} disagreed")
        if not kept:
            break
    return kept
