# SPDX-License-Identifier: Apache-2.0
"""Write one day's study pack with local models.

1. writer  -> outline JSON: summary, key points, diagram, comparison, questions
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

``Chat`` is ``(model, system, user, max_tokens) -> text`` so tests pass a fake.
A chat that also has ``.json(model, system, user, max_tokens, schema)`` gets
the JSON calls with a schema the runtime enforces (structured output).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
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
    "papers or product features; say 'it depends' only with the deciding factors. "
    "Teach the state of practice as of today's date (given above): prefer what is "
    "current over what was, and flag anything that may have changed since your "
    "training data rather than presenting it as settled."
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
debugging and trade-off questions the way real {title} loops ask them. Test
understanding, not recall: at most one "what is X" question; the others give a
concrete scenario (numbers, a failure, a constraint) and ask to predict, decide,
debug or justify, so a memorised definition cannot answer them. The
diagram has 4 to 9 nodes and shows how the concept works. The comparison table
has 3 to 5 rows comparing the concept with its alternatives (or its variants).
{extra}"""

ANSWER = """Concept: {concept}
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
If a picture helps, end with ONE diagram block (flow, sequence or table):
```diagram
{{"kind": "sequence", "actors": ["Client", "Server"],
 "messages": [{{"from": "Client", "to": "Server", "label": "request"}}]}}
```
Use the flow shape
{{"kind":"flow","nodes":[{{"id","label"}}],"edges":[{{"from","to","label"}}]}}
or the table shape {{"kind":"table","columns":[...],"rows":[[...]]}} or the class shape
{{"kind":"class","classes":[{{"name","stereotype","fields":[...],"methods":[...]}}],
 "relations":[{{"from","to","kind":"inherits|implements|has|uses","label"}}]}}
when those fit better.
{extra}"""

REVIEW = """You check an interview answer for factual errors.
Question: {q}
Answer:
<<<
{answer}
>>>
Reply with one JSON object and nothing else:
{{"ok": true or false, "issues": ["each factual error or important omission, short"],
  "tldr": "the correct core point of the answer, in one sentence under 25 words"}}
Set ok to false only for real errors, not style. The tldr states the fact a
candidate should remember (e.g. "Adding a node moves only about 1/N of keys"),
never your review: no words like "the answer", "incorrect" or "claims".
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

VERIFY = """Question: {q}
Answer under review:
<<<
{answer}
>>>
Another reviewer says this answer has these problems:
{issues}
Check each claim yourself. A claim is valid only if the answer really contains
that factual error or leaves out something an interviewer expects. A claim that
is itself wrong, vague, or only about style or wording is invalid.
Reply with one JSON object and nothing else:
{{"verdicts": [{{"n": 1, "valid": true or false, "why": "short reason"}}]}}
"""

REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "issues": {"type": "array", "items": {"type": "string"}},
        "tldr": {"type": "string"},
    },
    "required": ["ok", "issues", "tldr"],
}
VERIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "valid": {"type": "boolean"},
                    "why": {"type": "string"},
                },
                "required": ["n", "valid", "why"],
            },
        }
    },
    "required": ["verdicts"],
}
OUTLINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"q": {"type": "string"}, "level": {"type": "string"}},
                "required": ["q", "level"],
            },
        },
    },
    "required": ["title", "questions"],
}

PRIMER = """Concept: {concept}

The learner can program but may not know the basics this concept builds on.
The goal is understanding, not memorising: the learner should be able to
re-invent this concept from the problem. Teach it in Markdown, 400-600 words,
with exactly these sections:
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

BEGINNER = (
    "\nThe learner is new to this topic: it is a prerequisite of harder concepts "
    "they study. Teach it from first principles: define every term on first use, "
    "use an everyday analogy and small examples with real numbers. Only basic and "
    "intermediate questions, simplest first; end with how it is used in the "
    "senior-level concepts that build on it.\n"
)
BEGINNER_LEVELS = ("basic", "intermediate")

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
    chat: Chat,
    model: str,
    system: str,
    user: str,
    max_tokens: int,
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One JSON object from ``model``; one retry with the parse error and twice
    the tokens (a cut-off reply is the usual cause). With ``schema`` and a chat
    that supports it, the runtime constrains the reply to that schema."""
    structured = getattr(chat, "json", None) if schema is not None else None

    def call(text: str, tokens: int) -> str:
        if structured is not None:
            return str(structured(model, system, text, tokens, schema))
        return chat(model, system, text, tokens)

    try:
        return parse_json(call(user, max_tokens))
    except ValueError as exc:
        fix = call(
            user + f"\nYour last reply was not valid JSON ({exc}). Reply with the "
            "complete JSON object only, every string closed.",
            max_tokens * 2,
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


def outline(
    chat: Chat, writer: str, pick: Pick, n: int, extra: str = ""
) -> dict[str, Any]:
    system = SYSTEM.format(title=pick.role.title, focus=pick.role.focus)
    data = _json_call(
        chat,
        writer,
        system,
        OUTLINE.format(concept=pick.concept, n=n, title=pick.role.title, extra=extra),
        3000,
        OUTLINE_SCHEMA,
    )
    questions = [
        q
        for q in data.get("questions") or []
        if isinstance(q, dict) and str(q.get("q", "")).strip()
    ]
    if len(questions) < 3:
        raise ValueError(f"outline for {pick.concept!r} has {len(questions)} questions")
    allowed = BEGINNER_LEVELS if pick.source == "basics" else LEVELS
    for q in questions:
        q["level"] = q.get("level") if q.get("level") in allowed else "intermediate"
    data["questions"] = questions[:n]
    data["title"] = str(data.get("title") or pick.concept)
    return data


def _review(
    chat: Chat, reviewer: str, q: str, body: str, log: Log, context: str = ""
) -> dict[str, Any] | None:
    try:
        return _json_call(
            chat,
            reviewer,
            "You are a careful technical reviewer.",
            REVIEW.format(q=q, answer=body) + context,
            REVIEW_TOKENS,
            REVIEW_SCHEMA,
        )
    except ValueError as exc:
        log(f"  review skipped: {exc}")
        return None


_CRITIQUE = re.compile(
    r"\b(the answer|this answer|incorrect(ly)?|claims?|misrepresent|fails to)\b", re.I
)


def _tldr(verdict: dict[str, Any] | None) -> str:
    """The reviewer's one-liner, unless it is a critique instead of a summary."""
    text = str((verdict or {}).get("tldr") or "").strip()
    return "" if _CRITIQUE.search(text) else text


def _issues(verdict: dict[str, Any] | None) -> list[str]:
    if not verdict or verdict.get("ok") is not False:
        return []
    return [str(i).strip() for i in verdict.get("issues") or [] if str(i).strip()]


def confirm(
    chat: Chat,
    model: str,
    q: str,
    body: str,
    issues: list[str],
    log: Log,
    context: str = "",
) -> tuple[list[str], list[str]] | None:
    """(confirmed, rejected) reviewer claims, judged by a second model.

    None when the judge gave no usable reply: nothing is confirmed then.
    """
    if not issues:
        return [], []
    try:
        data = _json_call(
            chat,
            model,
            "You are a careful, fair technical judge.",
            VERIFY.format(
                q=q,
                answer=body,
                issues="\n".join(f"{n}. {i}" for n, i in enumerate(issues, 1)),
            )
            + context,
            judge_tokens(len(issues)),
            VERIFY_SCHEMA,
        )
    except ValueError as exc:
        log(f"  claim check skipped: {exc}")
        return None
    valid: set[int] = set()
    for v in data.get("verdicts") or []:
        if not isinstance(v, dict):
            continue
        try:
            n = int(str(v.get("n")))
        except (TypeError, ValueError):
            continue
        if v.get("valid") is True and 1 <= n <= len(issues):
            valid.add(n)
    confirmed = [i for n, i in enumerate(issues, 1) if n in valid]
    rejected = [i for n, i in enumerate(issues, 1) if n not in valid]
    return confirmed, rejected


REVIEW_TOKENS = 700


def judge_tokens(claims: int) -> int:
    """A verdict per claim: 12 claims with reasons do not fit in 700 tokens."""
    return max(REVIEW_TOKENS, 200 + 90 * claims)


def answer(
    chat: Chat,
    writer: str,
    reviewer: Reviewers,
    pick: Pick,
    q: dict[str, Any],
    log: Log,
    extra: str = "",
    context: str = "",
) -> dict[str, Any]:
    system = SYSTEM.format(title=pick.role.title, focus=pick.role.focus)
    text = chat(
        writer,
        system,
        ANSWER.format(concept=pick.concept, level=q["level"], q=q["q"], extra=extra),
        1400,
    )
    body, spec = split_answer(text)
    out: dict[str, Any] = {"q": q["q"], "level": q["level"]}
    out.update(check_answer(chat, writer, reviewer, system, q["q"], text, log, context))
    if out.pop("_keep_draft", True):
        out["answer_md"], out["diagram"] = body, spec
    return out


class Panel(tuple[str, ...]):
    """The reviewers plus how to use them; passes through as a plain sequence.

    ``judge``: the model that rules on the reviewers' claims ("" = the writer).
    ``first``: reviewers in the first round (0 = all at once). The others are
    asked only when ``escalate`` is on and the first round disagrees.
    """

    judge: str
    first: int
    escalate: bool

    def __new__(
        cls,
        items: Sequence[str] = (),
        judge: str = "",
        first: int = 0,
        escalate: bool = True,
    ) -> Panel:
        self = super().__new__(cls, tuple(items))
        self.judge, self.first, self.escalate = judge, first, escalate
        return self

    def lean(self) -> Panel:
        """Behind the time budget: one reviewer, no escalation."""
        return Panel(self, self.judge, 1, False)

    def only(self, items: Sequence[str]) -> Panel:
        """Other reviewers, same judge and rules."""
        return Panel(items, self.judge, self.first, self.escalate)


Reviewers = str | Sequence[str]


def _panel(reviewers: Reviewers) -> list[str]:
    items = [reviewers] if isinstance(reviewers, str) else list(reviewers)
    out: list[str] = []
    for r in items:
        if r and r not in out:
            out.append(r)
    return out


def disagree(by: dict[str, list[str]]) -> bool:
    """Some reviewers found problems and others found none."""
    return len({bool(v) for v in by.values()}) > 1


def panel_review(
    chat: Chat,
    reviewers: list[str],
    q: str,
    body: str,
    log: Log,
    context: str = "",
    first: int = 0,
    escalate: bool = True,
) -> tuple[str, list[str], dict[str, list[str]]] | None:
    """The panel checks ``body``: (tldr, merged claims, claims per reviewer).

    With ``first`` > 0 only that many reviewers check at first; the rest are
    asked when ``escalate`` is on and the first round disagrees or did not
    answer. None when no reviewer gave a usable reply. A claim two reviewers
    word the same way is asked once.
    """
    tldr = ""
    merged: list[str] = []
    by: dict[str, list[str]] = {}
    answered = False

    def ask(names: list[str]) -> None:
        nonlocal tldr, answered
        for r in names:
            verdict = _review(chat, r, q, body, log, context)
            if verdict is None:
                continue
            answered = True
            tldr = tldr or _tldr(verdict)
            mine = _issues(verdict)
            by[r] = mine
            for i in mine:
                if i.lower() not in {m.lower() for m in merged}:
                    merged.append(i)

    head = reviewers[:first] if first > 0 else reviewers
    rest = reviewers[len(head) :]
    ask(head)
    if rest and escalate and (disagree(by) or not by):
        log(f"  reviewers disagree; asking {len(rest)} more")
        ask(rest)
    return (tldr, merged, by) if answered else None


def _tally(by: dict[str, list[str]], confirmed: list[str]) -> dict[str, dict[str, int]]:
    ok = {c.lower() for c in confirmed}
    return {
        r: {
            "confirmed": sum(1 for i in claims if i.lower() in ok),
            "rejected": sum(1 for i in claims if i.lower() not in ok),
        }
        for r, claims in by.items()
    }


def check_answer(
    chat: Chat,
    writer: str,
    reviewer: Reviewers,
    system: str,
    q: str,
    text: str,
    log: Log,
    context: str = "",
) -> dict[str, Any]:
    """Fact-check ``text`` (writer's raw answer) with a reviewer panel; maybe revise.

    ``context`` (dated sources of a fresh concept) is shown to every reviewer
    and the judge, so a fact newer than their training data is not rejected.

    ``reviewer`` is one model or the panel (every installed chat model the
    roles allow, other families first). Every reviewer's claims are merged and
    judged by ``Panel.judge`` (the writer when none is set); only claims the
    judge accepts count. The revision is reviewed by the reviewers that checked
    the first draft, so the error counts compare like with like.

    Returns the pack fields: ``tldr``, ``check``, ``revised``, ``review_issues``
    and, when a revision is kept, ``answer_md``/``diagram`` with
    ``_keep_draft`` False.
    """
    body, spec = split_answer(text)
    panel = _panel(reviewer)
    judge = getattr(reviewer, "judge", "") or writer
    first = int(getattr(reviewer, "first", 0) or 0)
    escalate = bool(getattr(reviewer, "escalate", True))
    check: dict[str, Any] = {
        "reviewer": panel[0] if panel else "",
        "reviewers": panel,
        "judge": judge,
        "status": "unchecked",
        "confirmed": [],
        "rejected": [],
        "open": [],
    }
    out: dict[str, Any] = {
        "tldr": "",
        "check": check,
        "revised": False,
        "review_issues": [],
        "_keep_draft": True,
    }
    if not panel:
        return out
    found = panel_review(chat, panel, q, body, log, context, first, escalate)
    if found is None:
        return out
    out["tldr"], issues, by = found
    check["reviewers"] = list(by)  # the ones that answered
    judged = confirm(chat, judge, q, body, issues, log, context)
    if judged is None:  # no judgement: show the claims, change nothing
        check.update(status="disputed", open=issues)
        out["review_issues"] = issues
        return out
    confirmed, rejected = judged
    check.update(
        confirmed=confirmed,
        rejected=rejected,
        status="verified",
        by_reviewer=_tally(by, confirmed),
    )
    if rejected:
        log(f"  {len(rejected)} reviewer claim(s) rejected by {judge}")
    if not confirmed:
        return out
    log(f"  revising after {len(confirmed)} confirmed issue(s)")
    again = chat(
        writer,
        system,
        REVISE.format(q=q, answer=text, issues="\n".join(f"- {i}" for i in confirmed)),
        1400,
    )
    new_body, new_spec = split_answer(again)
    if len(new_body) <= 200:
        check.update(status="disputed", open=confirmed)
        out["review_issues"] = confirmed
        return out
    second = panel_review(chat, list(by), q, new_body, log, context)
    left = second[1] if second else []
    still = (confirm(chat, judge, q, new_body, left, log, context) or (left, []))[0]
    if second is not None and len(still) < len(confirmed):
        out.update(answer_md=new_body, diagram=new_spec or spec, revised=True)
        out["_keep_draft"] = False
        out["tldr"] = second[0] or out["tldr"]
        check.update(status="fixed" if not still else "disputed", open=still)
        out["review_issues"] = still
    else:  # the revision is not better: keep the first answer, show the issues
        log("  revision not better; kept the first answer")
        check.update(status="disputed", open=confirmed)
        out["review_issues"] = confirmed
    return out


def check_label(q: dict[str, Any]) -> str:
    """One line on how far an answer was fact-checked (page, cards, notes)."""
    c = q.get("check")
    if not isinstance(c, dict):  # packs written before cross-checking
        return "revised after review" if q.get("revised") else ""
    status = c.get("status")
    rej = len(c.get("rejected") or [])
    rejected = f"; {rej} wrong reviewer claim(s) ignored" if rej else ""
    if status == "verified":
        who = ", ".join(c.get("reviewers") or [c.get("reviewer")])
        return f"fact-checked by {who} and {c.get('judge')}{rejected}"
    if status == "fixed":
        n = len(c.get("confirmed") or [])
        return f"{n} confirmed error(s) fixed after cross-check{rejected}"
    if status == "disputed":
        return "open points: verify before you rely on them"
    return "not fact-checked"


def open_points(q: dict[str, Any]) -> list[str]:
    """What a disputed answer may get wrong; shown above the answer."""
    c = q.get("check")
    if not isinstance(c, dict) or c.get("status") != "disputed":
        return []
    return [str(x) for x in c.get("open") or [] if str(x).strip()][:5]


def reviewable(q: dict[str, Any]) -> bool:
    """Spaced review and quizzes skip answers with unresolved open points."""
    return not open_points(q)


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
    except ValueError:
        return []
    out = []
    for g in data.get("gaps") or []:
        if not isinstance(g, dict):
            continue
        ref = str(g.get("id", "")).strip().strip("[]").upper().lstrip("N")
        if not ref.isdigit() or not 1 <= int(ref) <= len(notes):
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
) -> dict[str, Any]:
    """The "basics first" section, checked by the same panel as every answer.

    Shaped like an answer (``q``/``answer_md``/``check``) so the renderers and
    ``check_answer`` reuse their code; ``prerequisites`` feeds ``basics.json``.
    """
    from workgraph.agents.study.basics import parse_prereqs

    system = SYSTEM.format(title=pick.role.title, focus=pick.role.focus)
    q = PRIMER_Q.format(concept=pick.concept)
    text = chat(writer, system, PRIMER.format(concept=pick.concept, extra=extra), 1600)
    body, spec = split_answer(text)
    out: dict[str, Any] = {"q": q, "level": "basic"}
    out.update(check_answer(chat, writer, reviewer, system, q, text, log, context))
    if out.pop("_keep_draft", True):
        out["answer_md"], out["diagram"] = body, spec
    out["prerequisites"] = parse_prereqs(out.get("answer_md", ""))
    return out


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
) -> dict[str, Any]:
    """Write the pack; ``saved``/``save`` let a killed run resume.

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
    hint = hint + srcs + (BEGINNER if pick.source == "basics" else "")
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
        data = outline(chat, writer, pick, n, outline_extra)
        progress = {"outline": data, "answers": []}
        if save:
            save(progress)
    basics = progress.get("primer")
    basics = basics if isinstance(basics, dict) else None
    if with_primer and basics is None:
        log(f"primer: the basics behind {pick.concept}")
        basics = primer(chat, writer, reviewer, pick, log, hint, srcs)
        progress["primer"] = basics
        if save:
            save(progress)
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
        answers.append(answer(chat, writer, reviewer, pick, q, log, answer_extra, srcs))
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
        "title": data["title"],
        "one_liner": str(data.get("one_liner") or ""),
        "why_it_matters": str(data.get("why_it_matters") or ""),
        "key_points": [str(p) for p in data.get("key_points") or []][:8],
        "pitfalls": [str(p) for p in data.get("pitfalls") or []][:5],
        "diagram": data.get("diagram"),
        "comparison": data.get("comparison"),
        **({"primer": basics} if basics else {}),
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
