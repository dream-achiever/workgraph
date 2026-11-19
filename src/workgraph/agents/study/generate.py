# SPDX-License-Identifier: Apache-2.0
"""Write one day's study pack with local models.

1. writer  -> outline JSON: summary, key points, diagram, comparison, questions
2. writer  -> a full Markdown answer per question (+ an optional diagram block)
3. reviewer-> JSON verdict per answer: factual issues and a one-line TL;DR
4. writer  -> one revision when the reviewer found issues

``Chat`` is ``(model, system, user, max_tokens) -> text`` so tests pass a fake.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from workgraph.agents.study.curriculum import Pick, Role

Chat = Callable[[str, str, str, int], str]
Log = Callable[[str], None]

_FENCE = re.compile(r"```diagram\s*(\{.*?\})\s*```", re.S)
LEVELS = ("basic", "intermediate", "senior", "staff")

SYSTEM = (
    "You are a staff-level engineer and interviewer at a top product company. You "
    "prepare a candidate for {title} interviews ({focus}). You are precise, concrete "
    "and practical: real numbers, real systems, real trade-offs. Never invent APIs, "
    "papers or product features; say 'it depends' only with the deciding factors."
)

OUTLINE = """Concept of the day: {concept}

Write the study outline as one JSON object and nothing else:
{{
 "title": "short concept title",
 "one_liner": "one sentence a senior engineer would say",
 "why_it_matters": "2-3 sentences: where this shows up in real systems and interviews",
 "key_points": ["6 crisp facts or rules of thumb, each under 20 words"],
 "diagram": {{"kind": "flow", "nodes": [{{"id": "a", "label": "under 4 words"}}],
              "edges": [{{"from": "a", "to": "b", "label": "under 4 words"}}]}},
 "comparison": {{"kind": "table",
                "columns": ["Option", "Strength", "Weakness", "Use when"],
                "rows": [["...", "...", "...", "..."]]}},
 "pitfalls": ["3 mistakes candidates make"],
 "questions": [{{"q": "interview question",
                "level": "basic|intermediate|senior|staff"}}]
}}
Rules: exactly {n} questions ordered from basic to staff, mixing theory, design,
debugging and trade-off questions the way real {title} loops ask them. The
diagram has 4 to 9 nodes and shows how the concept works. The comparison table
has 3 to 5 rows comparing the concept with its alternatives (or its variants).
"""

ANSWER = """Concept: {concept}
Interview question ({level}): {q}

Write the model answer a strong candidate gives, in Markdown, 300-500 words:
- open with a 1-2 sentence direct answer;
- then "### How it works" (numbered steps or bullets);
- then "### Trade-offs" (bullets, with when to choose what);
- then "### Example" (a concrete scenario with numbers, or a short
  code/pseudo-code block);
- then "### Follow-ups" (2 follow-up questions an interviewer asks, each with a
  one-line answer).
If a picture helps, end with ONE diagram block (flow, sequence or table):
```diagram
{{"kind": "sequence", "actors": ["Client", "Server"],
 "messages": [{{"from": "Client", "to": "Server", "label": "request"}}]}}
```
Use the flow shape
{{"kind":"flow","nodes":[{{"id","label"}}],"edges":[{{"from","to","label"}}]}}
or the table shape {{"kind":"table","columns":[...],"rows":[[...]]}} when those fit
better.
"""

REVIEW = """You check an interview answer for factual errors.
Question: {q}
Answer:
<<<
{answer}
>>>
Reply with one JSON object and nothing else:
{{"ok": true or false, "issues": ["each factual error or important omission, short"],
  "tldr": "the answer in one sentence under 25 words"}}
Set ok to false only for real errors, not style.
"""

REVISE = """Question: {q}
Your earlier answer:
<<<
{answer}
>>>
A reviewer found these problems:
{issues}
Rewrite the full answer in the same Markdown format, fixing every real problem.
Keep the diagram block if it was right.
"""

PROPOSE = """Past concepts already studied:
{past}

Name ONE new concept that {title} interviews often test ({focus}) and that is not
the same as any past concept. Reply with the concept name only, under 10 words.
"""


def parse_json(text: str) -> dict[str, Any]:
    """The first JSON object in ``text`` (models sometimes add fences or prose)."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in the model reply")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(obj, dict):
        raise ValueError("model reply is not a JSON object")
    return obj


def split_answer(text: str) -> tuple[str, dict[str, Any] | None]:
    """Markdown answer without its diagram block, and the diagram spec if valid."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    spec = None
    match = _FENCE.search(text)
    if match:
        try:
            spec = parse_json(match.group(1))
        except ValueError:
            spec = None
        text = (text[: match.start()] + text[match.end() :]).strip()
    return text, spec


def _json_call(
    chat: Chat, model: str, system: str, user: str, max_tokens: int
) -> dict[str, Any]:
    reply = chat(model, system, user, max_tokens)
    try:
        return parse_json(reply)
    except ValueError:
        fix = chat(
            model,
            system,
            user
            + "\nYour last reply was not valid JSON. Reply with the JSON object only.",
            max_tokens,
        )
        return parse_json(fix)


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


def outline(chat: Chat, writer: str, pick: Pick, n: int) -> dict[str, Any]:
    system = SYSTEM.format(title=pick.role.title, focus=pick.role.focus)
    data = _json_call(
        chat,
        writer,
        system,
        OUTLINE.format(concept=pick.concept, n=n, title=pick.role.title),
        3000,
    )
    questions = [
        q
        for q in data.get("questions") or []
        if isinstance(q, dict) and str(q.get("q", "")).strip()
    ]
    if len(questions) < 3:
        raise ValueError(f"outline for {pick.concept!r} has {len(questions)} questions")
    for q in questions:
        q["level"] = q.get("level") if q.get("level") in LEVELS else "intermediate"
    data["questions"] = questions[:n]
    data["title"] = str(data.get("title") or pick.concept)
    return data


def answer(
    chat: Chat, writer: str, reviewer: str, pick: Pick, q: dict[str, Any], log: Log
) -> dict[str, Any]:
    system = SYSTEM.format(title=pick.role.title, focus=pick.role.focus)
    text = chat(
        writer,
        system,
        ANSWER.format(concept=pick.concept, level=q["level"], q=q["q"]),
        1400,
    )
    body, spec = split_answer(text)
    verdict: dict[str, Any] = {}
    revised = False
    if reviewer:
        try:
            verdict = _json_call(
                chat,
                reviewer,
                "You are a careful technical reviewer.",
                REVIEW.format(q=q["q"], answer=body),
                500,
            )
        except ValueError as exc:
            log(f"  review skipped: {exc}")
        issues = [str(i) for i in verdict.get("issues") or [] if str(i).strip()]
        if verdict.get("ok") is False and issues:
            log(f"  revising after {len(issues)} reviewer issue(s)")
            again = chat(
                writer,
                system,
                REVISE.format(
                    q=q["q"], answer=text, issues="\n".join(f"- {i}" for i in issues)
                ),
                1400,
            )
            new_body, new_spec = split_answer(again)
            if len(new_body) > 200:
                body, spec, revised = new_body, new_spec or spec, True
    return {
        "q": q["q"],
        "level": q["level"],
        "answer_md": body,
        "diagram": spec,
        "tldr": str(verdict.get("tldr") or "").strip(),
        "review_issues": [str(i) for i in verdict.get("issues") or []],
        "revised": revised,
    }


def build_pack(
    chat: Chat, writer: str, reviewer: str, pick: Pick, n: int, log: Log
) -> dict[str, Any]:
    log(f"outline: {pick.concept} ({pick.role.id}) with {writer}")
    data = outline(chat, writer, pick, n)
    answers = []
    for i, q in enumerate(data["questions"], 1):
        log(f"answer {i}/{len(data['questions'])}: {q['q'][:80]}")
        answers.append(answer(chat, writer, reviewer, pick, q, log))
    return {
        "concept": pick.concept,
        "role": pick.role.id,
        "role_title": pick.role.title,
        "source": pick.source,
        "title": data["title"],
        "one_liner": str(data.get("one_liner") or ""),
        "why_it_matters": str(data.get("why_it_matters") or ""),
        "key_points": [str(p) for p in data.get("key_points") or []][:8],
        "pitfalls": [str(p) for p in data.get("pitfalls") or []][:5],
        "diagram": data.get("diagram"),
        "comparison": data.get("comparison"),
        "questions": answers,
        "models": {"writer": writer, "reviewer": reviewer},
    }
