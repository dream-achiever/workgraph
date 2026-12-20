# SPDX-License-Identifier: Apache-2.0
"""Text mock rounds: system design, behavioural, LLD, AI engineering, forward
deployed and production scenarios (plan v5 G1a, ADR-0081; ADR-0077 §34).

``career mock design|behavioural|lld|ai|fde|scenario``: the writer model plays
the interviewer.
It asks one question (a due debrief-bank question first, then the role's
design concepts, then the built-in list in ``rubrics.toml``) and pushes back
at least three times on a design (10x traffic, a region down, a cost cap)
or asks the behavioural follow-ups (your part, the number, what you would
change). A behavioural question shows matching confirmed brag entries as
material for the answer.

Deep mode (the default for every kind but behavioural): after each reply the
interviewer also digs into it once (``DIG``): the weakest or vaguest claim
in what you just said, "why that over the obvious alternative, and what
would make you switch?". Real interviewers go three levels down a thread;
canned challenges alone never do.

Grading is the cross-family judge of ADR-0077 §10: two judges of different
model families score every rubric line (0-10) against the chosen level. A
line counts only when both agree within ``AGREE`` points; otherwise it is
``disputed`` with both reasons. With one judge, lines are ``unchecked`` and
the mock does not count toward the trend. Weak agreed lines (< ``WEAK``)
become spaced-review items. Every mock is appended to ``mocks.jsonl``.
"""

from __future__ import annotations

import datetime as dt
import random
import re
import statistics
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.career import brag, debrief, review, store
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

KINDS = ("design", "behavioural", "lld", "ai", "fde", "scenario")
LEVELS = ("sde2", "senior", "staff", "principal")
AGREE = 2.0  # judges agree when their line scores differ by at most this
WEAK = 5.0
MIN_PUSHBACKS = {
    "design": 3,
    "behavioural": 2,
    "lld": 2,
    "ai": 3,
    "fde": 3,
    "scenario": 2,
}
# kinds whose questions also come from a study role's curriculum (study/curriculum.toml)
KIND_ROLE = {
    "lld": "lld",
    "ai": "ai-engineer",
    "fde": "forward-deployed",
    "scenario": "scenario",
}
BUILTIN = Path(__file__).with_name("rubrics.toml")

Chat = Callable[[str, str, str, int], str]
Model = tuple[Chat, str]
Ask = Callable[[str], str]
Say = Callable[[str], None]


@dataclass(frozen=True)
class Line:
    id: str
    name: str
    levels: dict[str, str]


@dataclass(frozen=True)
class Rubric:
    kind: str
    title: str
    lines: tuple[Line, ...]
    pushbacks: tuple[str, ...]
    questions: tuple[str, ...]


def mocks_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "mocks.jsonl"


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from None
    kinds = data.get("kinds")
    return kinds if isinstance(kinds, dict) else {}


def load_rubric(paths: HubPaths | None, kind: str) -> Rubric:
    """Built-in rubric for ``kind``, extended by ``~/.agents/career/rubrics.toml``."""
    if kind not in KINDS:
        raise ValueError(f"mock kind {kind!r}: one of {', '.join(KINDS)}")
    base = _read_toml(BUILTIN).get(kind) or {}
    mine: dict[str, Any] = {}
    if paths is not None:
        raw = _read_toml(store.career_dir(paths) / "rubrics.toml").get(kind)
        mine = raw if isinstance(raw, dict) else {}
    lines: dict[str, dict[str, Any]] = {}
    for src in (base, mine):
        for lid, spec in (src.get("lines") or {}).items():
            if isinstance(spec, dict):
                lines[str(lid)] = spec
    out = tuple(
        Line(
            lid,
            str(spec.get("name") or lid),
            {lv: str(spec.get(lv) or "") for lv in LEVELS},
        )
        for lid, spec in lines.items()
    )
    return Rubric(
        kind,
        str(mine.get("title") or base.get("title") or kind),
        out,
        tuple(
            str(x)
            for x in [*(base.get("pushbacks") or []), *(mine.get("pushbacks") or [])]
        ),
        tuple(
            str(x)
            for x in [*(base.get("questions") or []), *(mine.get("questions") or [])]
        ),
    )


# --------------------------------------------------------------- questions


@dataclass(frozen=True)
class Question:
    text: str
    source: str  # bank:<id> | curriculum:<role> | builtin | given
    key: str = ""  # review key when it came from the bank


def _recent_questions(paths: HubPaths, n: int = 20) -> set[str]:
    return {str(r.get("question")) for r in store.read_rows(mocks_path(paths))[-n:]}


def pick_question(
    paths: HubPaths,
    kind: str,
    role: str,
    rubric: Rubric,
    day: dt.date,
    rng: random.Random | None = None,
) -> Question:
    """A due bank question of this kind, else an unasked bank question, else a
    design concept of the role, else a built-in question; recent ones last."""
    rng = rng or random.Random()
    recent = _recent_questions(paths)
    bank = [
        q
        for q in debrief.load_bank(paths)["questions"]
        if q.get("kind") == kind and q.get("q")
    ]
    by_key = {f"bank:{q['id']}": q for q in bank}
    for key in review.due(review.load(paths), day, 50):
        q = by_key.get(key)
        if q and q["q"] not in recent:
            return Question(q["q"], key, key)
    fresh = [q for q in bank if q["q"] not in recent]
    if fresh:
        q = rng.choice(fresh)
        return Question(q["q"], f"bank:{q['id']}", f"bank:{q['id']}")
    pool: list[tuple[str, str]] = []
    if kind == "design" or kind in KIND_ROLE:
        from workgraph.agents.hub.curriculum import load_roles

        rid = KIND_ROLE.get(kind, role)
        try:
            r = load_roles(paths).get(rid)
        except (OSError, ValueError):
            r = None
        if r is not None and kind == "scenario":  # every scenario is a question
            pool = [(f"{c}. What do you do?", f"curriculum:{rid}") for c in r.concepts]
        elif r is not None:
            pool = [
                (re.sub(r"^Designing", "Design", c), f"curriculum:{rid}")
                for c in r.concepts
                if c.lower().startswith(("designing", "design "))
            ]
    pool += [(q, "builtin") for q in rubric.questions]
    unasked = [p for p in pool if p[0] not in recent] or pool
    if not unasked:
        raise ValueError(f"no {kind} questions: add some to rubrics.toml")
    text, source = rng.choice(unasked)
    return Question(text, source)


def brag_hints(paths: HubPaths, question: str, n: int = 3) -> list[dict[str, Any]]:
    """Confirmed brag entries that best match the question's words and tags."""
    words = set(re.findall(r"[a-z]{4,}", question.lower()))
    tag_words = {
        "incident": {"incident", "outage", "production", "failure", "pressure"},
        "leadership": {"lead", "influence", "disagreed", "decision", "team"},
        "mentoring": {"helped", "grow", "mentor", "engineer"},
        "delivery": {"deadline", "delivered", "tight"},
        "design": {"design", "technical", "architecture"},
    }
    scored = []
    for e in brag.entries(brag.load(paths), "confirmed"):
        text = " ".join(str(e.get(k) or "") for k in brag.FIELDS).lower()
        score = len(words & set(re.findall(r"[a-z]{4,}", text)))
        score += sum(3 for t in e.get("tags") or [] if words & tag_words.get(t, set()))
        scored.append((score, str(e.get("created", "")), e))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [e for s, _, e in scored[:n] if s > 0] or [e for _, _, e in scored[:1]]


def story_hints(paths: HubPaths, question: str, n: int = 2) -> list[dict[str, Any]]:
    """Confirmed incident stories (``stories.py``) whose words best match the
    question, shaped like brag entries (title, result) for the hint list."""
    from workgraph.agents.career import stories

    words = set(re.findall(r"[a-z]{4,}", question.lower()))
    incident = bool(words & {"incident", "outage", "production", "failure", "broke"})
    scored = []
    for s in stories.of_status(stories.load(paths), "confirmed"):
        text = stories.story_text(s).lower()
        score = len(words & set(re.findall(r"[a-z]{4,}", text))) + 5 * incident
        scored.append((score, int(s.get("drills", 0)), s))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [
        {"title": f"story {s['id']}: {s['title']}", "result": s.get("lesson") or ""}
        for sc, _, s in scored[:n]
        if sc > 0
    ]


# ------------------------------------------------------------- interviewer

PUSH = """You are interviewing a candidate for a {level} engineer role.
Question: {q}

The conversation so far:
{transcript}

Push back on their answer with this challenge, made specific to what they
said: "{challenge}"
Ask it as one short question (under 60 words). Do not answer it yourself and
do not praise them."""


DIG = (
    "Pick the weakest, vaguest or most hand-waved claim in the candidate's LAST "
    "answer and dig into it: why that choice over the obvious alternative, and "
    "what fact would make them switch?"
)
DIG_FALLBACK = (
    "Take the main choice you just made: why that over the most obvious "
    "alternative, and what would make you switch?"
)


def pushback(
    model: Model | None,
    level: str,
    question: str,
    turns: list[dict[str, str]],
    challenge: str,
) -> str:
    if model is None:
        return challenge
    from workgraph.agents.hub.llm import MODEL_ERRORS, strip_think

    chat, name = model
    try:
        text = strip_think(
            chat(
                name,
                "You are a demanding but fair senior interviewer.",
                PUSH.format(
                    level=level,
                    q=question,
                    transcript=_transcript(turns, 6000),
                    challenge=challenge,
                ),
                300,
            )
        ).strip()
    except MODEL_ERRORS:
        return challenge
    return text if 15 <= len(text) <= 600 else challenge


def _transcript(turns: list[dict[str, str]], limit: int = 12000) -> str:
    text = "\n\n".join(
        f"{'Interviewer' if t['who'] == 'interviewer' else 'Candidate'}: {t['text']}"
        for t in turns
    )
    return text[-limit:]


# ------------------------------------------------------------------ judges

JUDGE = """Score this {title} interview for a {level} engineer.

Rubric, one line each (what a {level} engineer is expected to show):
{lines}

Transcript:
<<<
{transcript}
>>>

Score each rubric line 0-10 against the {level} bar: 5 = meets the {level} bar
only partly, 7 = meets it, 9-10 = clearly above it. Judge only what the
candidate wrote; an unanswered line scores 0-2. Do not reward length.
Reply with one JSON object only:
{{"lines": [{{"id": "line id", "score": 0-10, "reason": "one short sentence"}}],
  "strong": ["what was good, short"], "fix": ["the most useful thing to fix, short"]}}
"""

JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "score": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "score", "reason"],
            },
        },
        "strong": {"type": "array", "items": {"type": "string"}},
        "fix": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["lines", "strong", "fix"],
}


FACTS = """

Measured facts about the candidate's work (from tools, not opinions). Use them:
cite the ones that matter in your reasons by rule and file:line, and do not
score a line above what these facts allow.
{facts}
"""


def judge_once(
    model: Model,
    rubric: Rubric,
    level: str,
    turns: list[dict[str, str]],
    facts: str = "",
) -> dict[str, Any]:
    from workgraph.agents.hub.llm import _json_call, strs

    chat, name = model
    lines = "\n".join(
        f"- {ln.id} ({ln.name}): {ln.levels.get(level, '')}" for ln in rubric.lines
    )
    data = _json_call(
        chat,
        name,
        "You are a fair, strict interview grader.",
        JUDGE.format(
            title=rubric.title, level=level, lines=lines, transcript=_transcript(turns)
        )
        + (FACTS.format(facts=facts.strip()) if facts.strip() else ""),
        1200,
        JUDGE_SCHEMA,
    )
    scores: dict[str, tuple[float, str]] = {}
    for row in data.get("lines") or []:
        if not isinstance(row, dict):
            continue
        lid = str(row.get("id") or "").strip()
        try:
            s = max(0.0, min(10.0, float(row.get("score", 0))))
        except (TypeError, ValueError):
            continue
        scores[lid] = (s, str(row.get("reason") or "")[:300])
    return {
        "model": name,
        "scores": scores,
        "strong": strs(data.get("strong"))[:4],
        "fix": strs(data.get("fix"))[:4],
    }


def combine(rubric: Rubric, verdicts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per rubric line: agreed (mean), disputed, unchecked (one judge) or missing."""
    out = []
    for ln in rubric.lines:
        got = [v["scores"][ln.id] for v in verdicts if ln.id in v["scores"]]
        row: dict[str, Any] = {
            "id": ln.id,
            "name": ln.name,
            "scores": [g[0] for g in got],
            "reasons": [g[1] for g in got],
        }
        if not got:
            row.update(status="missing", score=None)
        elif len(got) == 1:
            row.update(status="unchecked", score=None)
        elif max(g[0] for g in got) - min(g[0] for g in got) <= AGREE:
            row.update(
                status="agreed", score=round(statistics.mean(g[0] for g in got), 1)
            )
        else:
            row.update(status="disputed", score=None)
        out.append(row)
    return out


def judges_for(
    installed: list[dict[str, Any]], writer: str, configured: dict[str, str]
) -> list[str]:
    """Two judges of different families, never the interviewer when avoidable.

    ``configured`` may name ``reviewer`` and ``judge``. Falls back to two
    models of one family, then to one model (the mock is then ``unchecked``).
    """
    chat_models = feature_hooks.load("study.models").chat_models
    family = feature_hooks.load("study.models").family

    chat = chat_models(installed)
    named = [configured.get("reviewer", ""), configured.get("judge", "")]
    named = [n for n in named if n]
    if len(named) == 2:
        return named
    pool = [n for n in chat if n != writer] or chat
    first = named[0] if named else (pool[0] if pool else "")
    if not first:
        return []
    other = [n for n in pool if n != first and family(n) != family(first)]
    if not other:
        other = [n for n in chat if n != first and family(n) != family(first)]
    if not other:
        other = [n for n in pool if n != first]
    return [first, other[0]] if other else [first]


# -------------------------------------------------------------------- run


@dataclass
class Session:
    kind: str
    level: str
    role: str
    question: Question
    minutes: int
    turns: list[dict[str, str]] = field(default_factory=list)
    stopped: str = ""


def interview(
    rubric: Rubric,
    s: Session,
    ask: Ask,
    say: Say,
    interviewer: Model | None,
    hints: list[dict[str, Any]] | None = None,
    clock: Callable[[], float] = time.monotonic,
    rng: random.Random | None = None,
    deep: bool = False,
) -> Session:
    """Ask the question and the pushbacks (in ``deep`` mode each reply is dug
    into once, ``DIG``); stops on an empty answer or time."""
    rng = rng or random.Random()
    deadline = clock() + max(1, s.minutes) * 60
    say(f"\n{rubric.title} mock, {s.level} bar, {s.minutes} minutes.")
    say(f"Q: {s.question.text}")
    if hints:
        say("From your brag log (confirmed), material you could use:")
        for e in hints:
            say(f"  - {e.get('title')}: {e.get('result') or e.get('action')}")
    s.turns.append({"who": "interviewer", "text": s.question.text})
    answer = ask("Your answer (empty line ends):")
    if not answer.strip():
        s.stopped = "no answer"
        return s
    s.turns.append({"who": "candidate", "text": answer})
    challenges = list(rubric.pushbacks)
    first = MIN_PUSHBACKS.get(s.kind, 2)
    if s.kind != "behavioural" and len(challenges) > first:
        # the first ones are the rubric's core challenges; then one extra
        challenges = challenges[:first] + rng.sample(challenges[first:], 1)
    plan: list[str] = []
    for challenge in challenges:
        plan += [DIG, challenge] if deep else [challenge]
    if deep:
        plan.append(DIG)
    for challenge in plan:
        left = deadline - clock()
        if left <= 0:
            s.stopped = "time"
            say("\ntime is up")
            break
        text = pushback(interviewer, s.level, s.question.text, s.turns, challenge)
        if text == DIG:  # no model: a generic dig still goes one level down
            text = DIG_FALLBACK
        say(f"\n[{left / 60:.0f} min left] Interviewer: {text}")
        s.turns.append({"who": "interviewer", "text": text})
        reply = ask("Your answer:")
        if not reply.strip():
            s.turns.pop()  # the candidate ended here: do not grade the open challenge
            s.stopped = "ended"
            break
        s.turns.append({"who": "candidate", "text": reply})
    return s


def grade(
    rubric: Rubric, s: Session, judges: list[Model], facts: str = ""
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """(lines, verdicts, errors). A judge that fails is reported, not fatal.
    ``facts`` (static analysis, coverage numbers) are added to every judge's
    prompt so the grade cites them (ADR-0093 §7)."""
    from workgraph.agents.hub.llm import MODEL_ERRORS

    verdicts, errors = [], []
    for m in judges:
        try:
            verdicts.append(judge_once(m, rubric, s.level, s.turns, facts))
        except MODEL_ERRORS as exc:
            errors.append(f"{m[1]}: {str(exc)[:160]}")
    return combine(rubric, verdicts), verdicts, errors


def summary(lines: list[dict[str, Any]]) -> dict[str, Any]:
    agreed = [ln for ln in lines if ln["status"] == "agreed"]
    judged = [ln for ln in lines if ln["status"] in ("agreed", "disputed")]
    return {
        "overall": (
            round(statistics.mean(ln["score"] for ln in agreed), 1) if agreed else None
        ),
        "agreement": round(len(agreed) / len(judged), 2) if judged else None,
        "disputed": [ln["id"] for ln in lines if ln["status"] == "disputed"],
        "weak": [ln["id"] for ln in agreed if ln["score"] < WEAK],
    }


def save(
    paths: HubPaths,
    s: Session,
    lines: list[dict[str, Any]],
    verdicts: list[dict[str, Any]],
    interviewer: str,
    now: dt.datetime,
    pages: list[str] | None = None,
) -> dict[str, Any]:
    """Append the mock to ``mocks.jsonl`` and schedule weak lines for review.
    ``pages``: URLs of goal pages to read next (``study.index_source``);
    kept only when there are some."""
    stamp = store.now_iso(now)
    mid = store.short_id(s.kind, s.question.text, stamp)
    summ = summary(lines)
    row = {
        "id": mid,
        "at": stamp,
        "kind": s.kind,
        "role": s.role,
        "level": s.level,
        "question": s.question.text,
        "source": s.question.source,
        "minutes": s.minutes,
        "stopped": s.stopped,
        "interviewer": interviewer,
        "judges": [v["model"] for v in verdicts],
        "turns": s.turns,
        "lines": lines,
        "strong": [x for v in verdicts for x in v["strong"]][:6],
        "fix": [x for v in verdicts for x in v["fix"]][:6],
        **summ,
        **({"pages": list(pages)} if pages else {}),
    }
    store.append_row(mocks_path(paths), row)
    day = now.date()
    rv = review.load(paths)
    for ln in lines:
        if ln["id"] in summ["weak"]:
            review.schedule(rv, f"mock:{mid}:{ln['id']}", float(ln["score"]), day)
    if s.question.key and summ["overall"] is not None:
        review.schedule(rv, s.question.key, float(summ["overall"]), day)
    review.save(paths, rv)
    return row


def history(paths: HubPaths, kind: str | None = None) -> list[dict[str, Any]]:
    return [
        r for r in store.read_rows(mocks_path(paths)) if kind in (None, r.get("kind"))
    ]
