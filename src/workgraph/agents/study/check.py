# SPDX-License-Identifier: Apache-2.0
"""Fact-check one answer: reviewer panel, independent judge, one revision.

1. panel   -> JSON verdict per answer: factual issues and a one-line TL;DR.
   The first ``Panel.first`` reviewers check; the rest are asked only when
   those disagree (one finds problems, another finds none).
2. judge   -> rules on each reviewer claim; only claims it accepts count.
   The judge wrote neither the answer nor the claims (``Panel.judge``); the
   writer judges only when nothing else is installed.
3. writer  -> one revision with the confirmed issues; the first-round
   reviewers check it again and it is kept only when it has fewer confirmed
   errors (a weak or wrong reviewer can never make an answer worse).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from workgraph.agents.study.llm import Chat, Log, _json_call, split_answer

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
        names = c.get("reviewers") or [c.get("reviewer")]
        who = ", ".join(str(n) for n in names if n) or "reviewers"
        judge = f" and {c['judge']}" if c.get("judge") else ""
        return f"fact-checked by {who}{judge}{rejected}"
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
