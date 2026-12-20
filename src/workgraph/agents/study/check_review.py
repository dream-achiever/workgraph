# SPDX-License-Identifier: Apache-2.0
"""Answer review: the second-model panel review and the confirm pass of a checked
answer, with their prompts and schemas.

Split out of :mod:`workgraph.agents.study.check` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import re
from typing import Any

from workgraph.agents.hub.llm import (
    MODEL_ERRORS,
    Chat,
    Log,
    _json_call,
    strs,
)

REVIEW = """You check an interview answer for factual errors.
Question: {q}
Answer:
<<<
{answer}
>>>
Reply with one JSON object and nothing else:
{{"ok": true or false, "issues": ["each factual error, short"],
  "must_cover": ["each point a complete answer to THIS question must make, short"],
  "tldr": "the correct core point of the answer, in one sentence under 25 words"}}
Set ok to false only for real errors, not style or missing points. must_cover
lists 3 to 8 points an interviewer expects, whether or not this answer makes
them (they are checked separately). The tldr states the fact a
candidate should remember (e.g. "Adding a node moves only about 1/N of keys"),
never your review: no words like "the answer", "incorrect" or "claims".
"""


VERIFY = """Question: {q}
Answer under review:
<<<
{answer}
>>>
Another reviewer says this answer has these problems:
{issues}
Check each claim yourself. A claim is valid only if the answer really states
something false: a wrong fact, number, formula or mechanism, or advice that
would break a real system. A claim is invalid when it is itself wrong or vague,
when it is only about style or wording, when it is a judgement call that
experienced engineers would argue either way, or when it only says something
is missing or could be explained better (missing points are checked
separately). A claim about an error the answer has already corrected is invalid.
Reply with one JSON object and nothing else:
{{"verdicts": [{{"n": 1, "valid": true or false, "why": "short reason"}}]}}
"""


REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "issues": {"type": "array", "items": {"type": "string"}},
        "must_cover": {"type": "array", "items": {"type": "string"}},
        "tldr": {"type": "string"},
    },
    "required": ["ok", "issues", "must_cover", "tldr"],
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
    except MODEL_ERRORS as exc:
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
    return [i.strip() for i in strs(verdict.get("issues"))]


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
    except MODEL_ERRORS as exc:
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
    verdicts: list[dict[str, Any]] | None = None,
) -> tuple[str, list[str], dict[str, list[str]]] | None:
    """The panel checks ``body``: (tldr, merged claims, claims per reviewer).

    With ``first`` > 0 only that many reviewers check at first; the rest are
    asked when ``escalate`` is on and the first round disagrees or did not
    answer. None when no reviewer gave a usable reply. A claim two reviewers
    word the same way is asked once. ``verdicts`` (when given) collects every
    raw verdict, for the ``must_cover`` checklist.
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
            if verdicts is not None:
                verdicts.append(verdict)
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
