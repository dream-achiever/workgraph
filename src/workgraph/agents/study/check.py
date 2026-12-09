# SPDX-License-Identifier: Apache-2.0
"""Fact-check one answer until it is correct and complete (ADR-0077 §10, §16, §19-21).

1. panel   -> JSON verdict per answer: factual errors, the points a complete
   answer must cover (``must_cover``) and a one-line TL;DR. The first
   ``Panel.first`` reviewers check; the rest only when those disagree.
2. code    -> arithmetic, code blocks and known facts are checked without a
   model (``sanity.py``); a hit is a confirmed error.
3. judge   -> rules on each reviewer claim, then on every claim of the answer
   with the reference passages (``claims.py``), then on the checklist
   (``rubric.py``). The judge wrote neither the answer nor the claims.
4. writer  -> revises with the errors, the missing points and the unconfirmed
   statements, up to ``Panel.rounds`` times; a revision is kept only when it is
   strictly better (errors, then missing points, then unconfirmed claims), so
   a weak reviewer can never make an answer worse. With ``Panel.rewrite`` an
   answer that is still wrong is written again from scratch and the better of
   the two is kept.

The status says what is known: ``disputed`` (an error is left), ``incomplete``
(a needed point is missing), ``fixed`` or ``verified``; ``grounded`` is true
only when most claims cite a source and the judge is proven (``study eval``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from workgraph.agents.study import claims as claimsmod
from workgraph.agents.study import minicheck, refs, rubric, sanity
from workgraph.agents.study.llm import (
    MODEL_ERRORS,
    Chat,
    Log,
    _json_call,
    split_answer,
    strs,
)

DEFAULT_ROUNDS = 2  # revisions per answer while a pack is written
IMPROVE_ROUNDS = 3  # revisions per answer in background improvement
# answers checked by an older pipeline are re-checked: below RECHECK_ALL_BELOW
# every answer, below CHECK_VERSION only those that failed or were incomplete
# (v3: omissions and judgement calls are no longer errors)
CHECK_VERSION = 3
RECHECK_ALL_BELOW = 2
LEARNER = "The learner reports this answer is wrong:"  # a flag, judged as a claim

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

REVISE = """Question: {q}
Your earlier answer:
<<<
{answer}
>>>
A reviewer found these problems:
{issues}
Rewrite the full answer in the same Markdown format: fix every error, add every
missing point, and qualify (with the deciding condition) or remove every
unconfirmed statement. Keep what was right. Keep the diagram block if it was right.
"""

REWRITE = """Interview question: {q}
An earlier answer kept failing a fact-check on:
{errors}
Write a new model answer from scratch, in Markdown, 300-500 words: a 1-2
sentence direct answer, then "### How it works", "### Trade-offs", "### Example"
(numbers you can check) and "### Follow-ups". It must make these points:
{points}
State only what you are sure of; give the deciding condition instead of a
guess.{evidence}"""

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


class Panel(tuple[str, ...]):
    """The reviewers plus how to use them; passes through as a plain sequence.

    ``judge``: the model that rules on the reviewers' claims ("" = the writer).
    ``first``: reviewers in the first round (0 = all at once). The others are
    asked only when ``escalate`` is on and the first round disagrees.
    ``rounds``: revisions at most; ``rewrite``: write a still-wrong answer
    again from scratch; ``proven``: the judge passed ``study eval``;
    ``grounder``: a grounding checker that confirms each cited passage
    (``minicheck``; "" = none). ``judge2``: a second judge; a claim is then
    an error only when both judges say so, and true only when both do
    (two-judge agreement, ADR-0077 §21); ``proven`` is then the pair's.
    """

    judge: str
    judge2: str
    first: int
    escalate: bool
    rounds: int
    rewrite: bool
    proven: bool
    grounder: str

    def __new__(
        cls,
        items: Sequence[str] = (),
        judge: str = "",
        first: int = 0,
        escalate: bool = True,
        rounds: int = DEFAULT_ROUNDS,
        rewrite: bool = False,
        proven: bool = False,
        grounder: str = "",
        judge2: str = "",
    ) -> Panel:
        self = super().__new__(cls, tuple(items))
        self.judge, self.first, self.escalate = judge, first, escalate
        self.rounds, self.rewrite, self.proven = rounds, rewrite, proven
        self.grounder = grounder
        self.judge2 = judge2 if judge2 and judge2 != judge else ""
        return self

    def _with(
        self,
        items: Sequence[str] | None = None,
        *,
        first: int | None = None,
        escalate: bool | None = None,
        rounds: int | None = None,
        rewrite: bool | None = None,
    ) -> Panel:
        return Panel(
            self if items is None else items,
            self.judge,
            self.first if first is None else first,
            self.escalate if escalate is None else escalate,
            self.rounds if rounds is None else rounds,
            self.rewrite if rewrite is None else rewrite,
            self.proven,
            self.grounder,
            self.judge2,
        )

    def lean(self) -> Panel:
        """Behind the time budget: one reviewer, no escalation, one revision."""
        return self._with(
            first=1, escalate=False, rounds=min(1, self.rounds), rewrite=False
        )

    def only(self, items: Sequence[str]) -> Panel:
        """Other reviewers, same judge and rules."""
        return self._with(items)

    def thorough(self, rounds: int = IMPROVE_ROUNDS) -> Panel:
        """Background improvement: more revisions, and a rewrite if still wrong."""
        return self._with(rounds=max(self.rounds, rounds), rewrite=True)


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


def _tally(by: dict[str, list[str]], confirmed: list[str]) -> dict[str, dict[str, int]]:
    ok = {c.lower() for c in confirmed}
    return {
        r: {
            "confirmed": sum(1 for i in claims if i.lower() in ok),
            "rejected": sum(1 for i in claims if i.lower() not in ok),
        }
        for r, claims in by.items()
    }


def raw_answer(body: str, spec: dict[str, Any] | None) -> str:
    """Markdown answer plus its diagram block, as the writer produces it."""
    return body + (f"\n\n```diagram\n{json.dumps(spec)}\n```" if spec else "")


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for i in items:
        key = " ".join(i.lower().split()).rstrip(".")
        if i.strip() and key not in seen:
            seen.add(key)
            out.append(i)
    return out


@dataclass
class Eval:
    """One evaluation of one version of an answer."""

    tldr: str = ""
    by: dict[str, list[str]] = field(default_factory=dict)
    issues: list[str] = field(
        default_factory=list
    )  # reviewer + diagram + learner claims
    judged: bool = False
    confirmed: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)  # confirmed in code
    claims: dict[str, Any] | None = None
    coverage: dict[str, Any] | None = None
    paired: bool = False  # both judges ruled (two-judge agreement)
    extra: list[dict[str, str]] = field(default_factory=list)  # per-claim passages

    @property
    def errors(self) -> list[str]:
        contradicted = list((self.claims or {}).get("contradicted") or [])
        return _dedupe(self.rules + self.confirmed + contradicted)

    @property
    def missing(self) -> list[str]:
        return list((self.coverage or {}).get("missing") or [])

    @property
    def unsupported(self) -> list[str]:
        return list((self.claims or {}).get("unsupported") or [])

    def key(self) -> tuple[int, int, int]:
        """Smaller is better: errors first, then missing points, then doubts."""
        return len(self.errors), len(self.missing), len(self.unsupported)

    def todo(self) -> str:
        parts = []
        for title, items in (
            ("Errors (fix each)", self.errors),
            ("Missing points (add each)", self.missing),
            ("Unconfirmed statements (qualify or remove each)", self.unsupported),
        ):
            if items:
                parts.append(title + ":\n" + "\n".join(f"- {i}" for i in items))
        return "\n".join(parts)


def check_answer(
    chat: Chat,
    writer: str,
    reviewer: Reviewers,
    system: str,
    q: str,
    text: str,
    log: Log,
    context: str = "",
    evidence: str = "",
    evidence_meta: list[dict[str, str]] | None = None,
    flag_note: str = "",
    news_note: str = "",
    claim_evidence: Callable[[str], list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """Fact-check ``text`` (writer's raw answer) until correct and complete.

    ``context`` (dated sources of a fresh concept) and ``evidence``
    (reference passages, ``refs.block``) are shown to every reviewer and the
    judge, so a fact newer than their training data is not rejected and each
    claim can be ruled on against a source. ``evidence_meta`` is what the pack
    keeps about those passages. ``flag_note``: the learner said the answer is
    wrong; it is judged as one more claim. ``news_note``: a newer source was
    added to ``context`` (news.py); judged as one more claim too.

    ``reviewer`` is one model or a :class:`Panel` (judge, rounds, rewrite,
    proven). Returns the pack fields: ``tldr``, ``check``, ``revised``,
    ``review_issues`` and, when a revision is kept, ``answer_md``/``diagram``
    with ``_keep_draft`` False.
    """
    body, spec = split_answer(text)
    panel = _panel(reviewer)
    judge = getattr(reviewer, "judge", "") or writer
    judge2 = str(getattr(reviewer, "judge2", "") or "")
    if judge2 in (judge, writer):
        judge2 = ""  # a second judge must be another model than both
    first = int(getattr(reviewer, "first", 0) or 0)
    escalate = bool(getattr(reviewer, "escalate", True))
    rounds = int(getattr(reviewer, "rounds", DEFAULT_ROUNDS))
    rewrite = bool(getattr(reviewer, "rewrite", False))
    proven = bool(getattr(reviewer, "proven", False))
    grounder = str(getattr(reviewer, "grounder", "") or "")
    ctx = context + evidence
    known = sanity.load_facts()
    check: dict[str, Any] = {
        "version": CHECK_VERSION,
        "reviewer": panel[0] if panel else "",
        "reviewers": panel,
        "judge": judge,
        **({"judge2": judge2} if judge2 else {}),
        "judge_proven": proven,
        "status": "unchecked",
        "judged": False,  # a judge ruled on the claims in this check
        "confirmed": [],
        "rejected": [],
        "open": [],
        "evidence": list(evidence_meta or []),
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
    learner = [f"{LEARNER} {flag_note}"] if flag_note else []
    if news_note:
        learner.append(news_note)

    def evaluate(
        b: str,
        s: dict[str, Any] | None,
        names: list[str],
        rnd_first: int,
        esc: bool,
        points: list[str] | None,
        prior: list[str] | None = None,
    ) -> Eval | None:
        verdicts: list[dict[str, Any]] = []
        found = panel_review(chat, names, q, b, log, ctx, rnd_first, esc, verdicts)
        if found is None:
            return None
        ev = Eval(tldr=found[0], by=found[2])
        found_rules = sanity.check(b, s, known)
        ev.rules = found_rules.errors
        # a revision is judged on the errors it was asked to fix too, so it is
        # compared with the earlier answer on the same claims (a fresh review
        # alone moves the target and a fix is never "strictly better")
        ev.issues = _dedupe(found[1] + found_rules.claims + learner + (prior or []))
        judged = confirm(chat, judge, q, b, ev.issues, log, ctx)
        if judged is None:
            return ev
        ev.judged = True
        ev.confirmed, ev.rejected = judged
        sentences = claimsmod.facts(claimsmod.split(b))
        cctx = ctx
        if claim_evidence is not None:  # a passage found for each claim's words
            ev.extra = refs.for_claims(
                claim_evidence, sentences, list(evidence_meta or [])
            )
            cctx = ctx + refs.block(ev.extra)
        rows = claimsmod.judge(chat, judge, q, sentences, cctx, log)
        if judge2:  # two-judge agreement: an error or a truth needs both
            second = confirm(chat, judge2, q, b, ev.issues, log, ctx)
            rows2 = (
                claimsmod.judge(chat, judge2, q, sentences, cctx, log)
                if rows is not None
                else None
            )
            if second is not None and rows2 is not None and rows is not None:
                both = set(second[0])
                ev.rejected += [i for i in ev.confirmed if i not in both]
                ev.confirmed = [i for i in ev.confirmed if i in both]
                rows = claimsmod.agree(rows, rows2)
                ev.paired = True
            else:
                log(f"  second judge {judge2} gave no usable reply: one judge only")
        if rows is not None and grounder:
            rows = minicheck.apply(chat, grounder, rows, cctx, log)
        ev.claims = claimsmod.summary(rows) if rows is not None else None
        pts = points if points is not None else rubric.candidates(verdicts)
        ev.coverage = rubric.score(
            chat, judge, q, b, pts, log, fixed=points is not None
        )
        return ev

    found = evaluate(body, spec, panel, first, escalate, None)
    if found is None:
        return out
    best: Eval = found
    out["tldr"] = best.tldr
    check["reviewers"] = list(best.by)  # the ones that answered
    if not best.judged:  # no judgement: show the claims, change nothing
        check.update(status="disputed", open=_dedupe(best.rules + best.issues))
        out["review_issues"] = check["open"]
        return out
    initial = best
    check.update(
        judged=True,
        confirmed=initial.errors,
        rejected=initial.rejected,
        by_reviewer=_tally(initial.by, initial.confirmed),
        rules=initial.rules,
    )
    if initial.rejected:
        log(f"  {len(initial.rejected)} reviewer claim(s) rejected by {judge}")
    best_body, best_spec, revised, used = body, spec, False, 0
    names = list(initial.by)
    points = (initial.coverage or {}).get("points") or None

    def consider(new_text: str, what: str) -> bool:
        nonlocal best, best_body, best_spec, revised
        nb, ns = split_answer(new_text)
        if len(nb) <= 200:
            kept = "first" if best is initial else "earlier"
            log(f"  {what} too short; kept the {kept} answer")
            return False
        ev = evaluate(nb, ns or best_spec, names, 0, False, points, best.errors)
        if ev is None or not ev.judged or ev.key() >= best.key():
            kept = "first" if best is initial else "earlier"
            log(f"  {what} not better; kept the {kept} answer")
            return False
        best, best_body, best_spec, revised = ev, nb, ns or best_spec, True
        return True

    while used < rounds and best.key() != (0, 0, 0):
        used += 1
        e, m, u = best.key()
        log(
            f"  revising (round {used}): {e} error(s), {m} missing point(s), "
            f"{u} unconfirmed"
        )
        try:
            again = chat(
                writer,
                system,
                REVISE.format(
                    q=q, answer=raw_answer(best_body, best_spec), issues=best.todo()
                )
                + evidence,
                1400,
            )
        except MODEL_ERRORS as exc:
            log(f"  revision failed ({exc}); kept the earlier answer")
            break
        if not consider(again, "revision"):
            break
    rewrote = False
    if rewrite and best.errors:
        rewrote = True
        log("  still wrong: writing the answer again from scratch")
        try:
            fresh = chat(
                writer,
                system,
                REWRITE.format(
                    q=q,
                    errors="\n".join(f"- {x}" for x in best.errors),
                    points="\n".join(f"- {p}" for p in points or [])
                    or "- (the core points)",
                    evidence=evidence,
                ),
                1400,
            )
        except MODEL_ERRORS as exc:
            log(f"  rewrite failed ({exc}); kept the earlier answer")
        else:
            consider(fresh, "rewrite")
    if revised:
        out.update(answer_md=best_body, diagram=best_spec, revised=True)
        out["_keep_draft"] = False
        out["tldr"] = best.tldr or out["tldr"]
    if best.errors:
        status = "disputed"
    elif best.missing:
        status = "incomplete"
    elif revised and (initial.errors or initial.missing):
        status = "fixed"
    else:
        status = "verified"
    if best.extra:  # the per-claim passages the claims cite (refs.for_claims)
        check["evidence"] = list(check["evidence"]) + refs.meta(best.extra)
    check.update(
        status=status,
        open=best.errors,
        claims=best.claims,
        coverage=best.coverage,
        rounds=used,
        rewritten=rewrote,
        grounded=bool(
            status in ("verified", "fixed")
            and proven
            and (best.paired or not judge2)
            and check["evidence"]
            and claimsmod.grounded(best.claims)
        ),
    )
    out["review_issues"] = best.errors
    return out


def _who(c: dict[str, Any]) -> str:
    names = c.get("reviewers") or [c.get("reviewer")]
    who = ", ".join(str(n) for n in names if n) or "reviewers"
    return who + (f" and {c['judge']}" if c.get("judge") else "")


def check_label(q: dict[str, Any]) -> str:
    """One line on how far an answer was checked (page, cards, notes).

    From strongest to weakest: source-backed, checked by models (judge proven
    or not), incomplete, open points, flagged, not checked. "Verified" is never
    used for model agreement alone.
    """
    c = q.get("check")
    if flagged(q):
        return (
            "you flagged this answer: it is re-checked first; "
            "verify before you rely on it"
        )
    if not isinstance(c, dict):  # packs written before cross-checking
        return "revised after review" if q.get("revised") else ""
    status = c.get("status")
    rej = len(c.get("rejected") or [])
    rejected = f"; {rej} wrong reviewer claim(s) ignored" if rej else ""
    if status == "disputed":
        return "open points: verify before you rely on them"
    if status not in ("verified", "fixed", "incomplete"):
        return "not fact-checked"
    if c.get("version", 1) < RECHECK_ALL_BELOW:  # v1 pipeline: its own words
        if status == "fixed":
            n = len(c.get("confirmed") or [])
            return f"{n} confirmed error(s) fixed after cross-check{rejected}"
        return f"fact-checked by {_who(c)}{rejected}"
    parts = []
    s = c.get("claims") or {}
    if c.get("grounded"):
        parts.append(
            f"source-backed: {s.get('sourced', 0)} of {s.get('total', 0)} "
            "claims cite a source"
        )
    if status == "fixed":
        n = len(c.get("confirmed") or [])
        parts.append(
            f"{n} confirmed error(s) fixed after cross-check"
            if n
            else "completed after cross-check"
        )
    if status == "incomplete":
        cov = c.get("coverage") or {}
        total = len(cov.get("points") or [])
        miss = len(cov.get("missing") or [])
        parts.append(
            f"covers {total - miss} of {total} key points (missing ones listed)"
        )
    proven = "" if c.get("judge_proven") else ", judge not proven"
    parts.append(f"checked by {_who(c)}{proven}")
    doubts = len(s.get("unsupported") or [])
    if doubts:
        parts.append(f"{doubts} unconfirmed statement(s)")
    return "; ".join(parts) + rejected


def flagged(q: dict[str, Any]) -> bool:
    """The learner flagged the answer and no re-check has settled it yet."""
    f = q.get("flag")
    return isinstance(f, dict) and f.get("status") == "open"


def missing_points(q: dict[str, Any]) -> list[str]:
    """Needed points the answer still leaves out (shown with the answer)."""
    c = q.get("check")
    if not isinstance(c, dict):
        return []
    return [str(x) for x in (c.get("coverage") or {}).get("missing") or []][:5]


def unconfirmed(q: dict[str, Any]) -> list[str]:
    c = q.get("check")
    if not isinstance(c, dict):
        return []
    return [str(x) for x in (c.get("claims") or {}).get("unsupported") or []][:5]


def sources(q: dict[str, Any]) -> list[dict[str, str]]:
    """Reference passages the answer was checked against."""
    c = q.get("check")
    if not isinstance(c, dict):
        return []
    return [e for e in c.get("evidence") or [] if isinstance(e, dict) and e.get("url")]


def open_points(q: dict[str, Any]) -> list[str]:
    """What a disputed or flagged answer may get wrong; shown above the answer."""
    out = []
    if flagged(q):
        note = str(q["flag"].get("note") or "").strip()
        out.append("You flagged this answer as wrong" + (f": {note}" if note else "."))
    c = q.get("check")
    if isinstance(c, dict) and c.get("status") == "disputed":
        out += [str(x) for x in c.get("open") or [] if str(x).strip()]
    return out[:5]


FAILED_NOTE = (
    "This answer failed checking: the points above are what the check found "
    "wrong. The draft is hidden until a re-check passes (`workgraph agents study "
    "improve` keeps trying in the background)."
)
DRAFT_LABEL = "Draft that failed checking (do not learn from it)"


def failed(q: dict[str, Any]) -> bool:
    """Errors are still open (or the learner's flag is): the draft must never
    be read as a model answer, and its unchecked TL;DR is not shown."""
    return bool(open_points(q))


def reviewable(q: dict[str, Any]) -> bool:
    """Spaced review and quizzes skip answers with unresolved open points."""
    return not open_points(q)
