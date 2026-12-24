# SPDX-License-Identifier: Apache-2.0
"""``study tutor``: a Socratic tutor that asks before it tells (ADR-0094).

The daily pack's core tells a story: the problem, the obvious fix, why that fix
breaks, the idea that removes the break. Reading that chain is not the same as
producing it. The tutor turns each link into a question the learner answers in
their own words, adds a "what if" that needs the same reasoning in a changed
situation, and ends with an explain-back graded by the quiz grader.

Grounding: the tutor teaches only from checked text (the pack's core and
primer, and the developer's own notes). When the learner is stuck it shows the
checked text of the stage, never a model-written answer, and a hint that gives
the answer away is replaced by a fixed nudge (:func:`leaks`).
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub.llm import MODEL_ERRORS, Chat, _json_call, strs
from workgraph.agents.study.config import study_dir
from workgraph.agents.study.core.packs import load_pack
from workgraph.agents.study.pack import mastery, understand
from workgraph.state import append_text, write_text_atomic

Ask = Callable[[str], str]
Say = Callable[[str], None]

STAGES = ("problem", "naive", "breaks", "fix", "transfer")
LABEL = {
    "problem": "Why it has to exist",
    "naive": "The obvious first fix",
    "breaks": "Why that fix breaks",
    "fix": "The idea that removes the break",
    "transfer": "What if",
}
FALLBACK_Q = {
    "problem": "Forget the name '{c}'. What goes wrong in a real system without "
    "it? Describe the failure a user or an on-call engineer would see.",
    "naive": "You are the first engineer to hit that problem. What is the "
    "simplest fix you would try, and why does it look good?",
    "breaks": "Push that simple fix to production scale or into a failure. "
    "Where exactly does it break, and why?",
    "fix": "What idea removes that break? Say what it changes and what it costs.",
    "transfer": "Change one constraint (ten times the load, a network split, or "
    "a slower disk). Does the idea behind '{c}' still hold? Reason it out.",
}
NUDGE = {
    "problem": "Think of the moment it fails: who notices, and what do they see?",
    "naive": "What would you try with one server and no time to design?",
    "breaks": "Add a second machine, a crash or a slow network. What goes wrong?",
    "fix": "What must stay true even when that failure happens?",
    "transfer": "Which part of your earlier reasoning depended on the old constraint?",
}
# What a stage's answer is for; "naive" asks for the flawed first try on purpose
EXPECT = {
    "problem": "the failure or pain that makes the concept necessary",
    "naive": "a plausible FIRST attempt that a smart beginner would try. It is "
    "meant to be flawed: naming a flawed but plausible fix is CORRECT here and "
    "is never a misconception",
    "breaks": "why that first attempt fails (the cause, not just the symptom)",
    "fix": "the idea that removes the failure, and what it costs",
    "transfer": "whether and why the idea still holds in the changed situation",
}
MAX_TRIES = 3
POINTS = {"first": 2, "hinted": 1, "revealed": 0}
LEAK_SHARE = 0.6  # a hint holding this share of the answer's words gives it away
_WORD = re.compile(r"[a-z][a-z0-9-]{3,}")
_STOP = frozenset(
    {
        "that",
        "this",
        "with",
        "from",
        "they",
        "them",
        "then",
        "than",
        "when",
        "what",
        "which",
        "while",
        "where",
        "there",
        "their",
        "these",
        "those",
        "because",
        "would",
        "could",
        "should",
        "about",
        "into",
        "also",
        "have",
        "been",
        "more",
        "most",
        "only",
        "other",
        "some",
        "such",
        "very",
        "each",
        "every",
        "just",
        "like",
        "does",
        "done",
    }
)

QUESTIONS = """You are a Socratic tutor for a senior engineer preparing for
interviews. Concept: {concept}

Checked material (the only facts you may use):
<<<
{sources}
>>>

Write one question per stage. Each question makes the learner WORK OUT the
step; it never states or hints at the answer. Plain words, under 45 words each.
- problem: why must this concept exist? Ask about the failure without it.
- naive: what would a smart beginner try first?
- breaks: why does that first try break?
- fix: what idea removes the break, and at what cost?
- transfer: a changed situation (scale, failure, constraint) not in the
  material, which needs the same reasoning.
Reply with one JSON object: {{"problem": "...", "naive": "...", "breaks": "...",
"fix": "...", "transfer": "..."}}
"""

TURN = """You are a Socratic tutor. Concept: {concept}
Stage: {label}. A good answer gives {expect}.
Question asked: {question}
What a correct answer must contain (checked; NEVER reveal it):
<<<
{target}
>>>
Checked material:
<<<
{sources}
>>>
Earlier tries at this stage:
{history}
Learner's answer:
<<<
{answer}
>>>
Judge the REASONING, not the wording. The checked text is ONE example; accept
any answer with the same cause and effect, even with other details, numbers or
scenarios. Never require its specific numbers, names or story.
"got": the key reasoning is there. "partial": on the right track, one step
missing. "wrong": a wrong idea. "misconception" names a WRONG belief the
learner stated; leave it empty when the answer is only incomplete.
Reply with one JSON object only:
{{"verdict": "got|partial|wrong", "misconception": "the wrong mental model, or
empty", "hint": "ONE short question that moves them one step closer, never
the answer"}}
"""

TURN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["got", "partial", "wrong"]},
        "misconception": {"type": "string"},
        "hint": {"type": "string"},
    },
    "required": ["verdict", "misconception", "hint"],
}


@dataclass
class Topic:
    """What the tutor teaches: a checked pack and the notes that fit it."""

    concept: str
    pack: str  # the pack folder name
    core: dict[str, Any]
    primer: str = ""
    notes: list[dict[str, Any]] = field(default_factory=list)
    # goal pages of your website index (index_source.pages), after the notes
    pages: list[dict[str, Any]] = field(default_factory=list)

    def target(self, stage: str) -> str:
        """The checked text a stage's answer must reach."""
        if stage == "transfer":
            return "\n".join(strs(self.core.get("keep"))) or str(
                self.core.get("fix") or ""
            )
        return str(self.core.get(stage) or "")

    def sources(self, limit: int = 4000) -> str:
        parts = [understand.markdown(self.core).replace(understand.TUTOR_LINE, "")]
        if self.primer:
            parts.append("Primer:\n" + self.primer)
        for n in self.notes:
            parts.append(f"Your note {n.get('name', '')} > {n.get('heading', '')}:\n"
                         + str(n.get("text", "")))  # fmt: skip
        for pg in self.pages:
            head = f"Your indexed page {pg.get('title', '')} ({pg.get('url', '')})"
            parts.append(f"{head}:\n{pg.get('text', '')}")
        return "\n\n".join(p for p in parts if p.strip())[:limit]


# -------------------------------------------------------------------- finding
def _packs(packs: Path) -> list[Path]:
    return sorted((p.parent for p in packs.glob("*/pack.json")), reverse=True)


def topic_of(pack_dir: Path) -> Topic | None:
    """A pack with a usable core; None for an old pack without one."""
    try:
        pack = load_pack(pack_dir)
    except (OSError, ValueError):
        return None
    core = pack.get("understand") or {}
    if not understand.usable(core):
        return None
    primer = pack.get("primer") or {}
    text = str(primer.get("answer_md") or primer.get("tldr") or "")
    return Topic(
        concept=str(pack.get("concept") or pack.get("title") or pack_dir.name),
        pack=pack_dir.name,
        core=core,
        primer=text,
    )


def find(packs: Path, concept: str = "", latest: Path | None = None) -> Topic | None:
    """``concept`` empty: the latest pack. Else the newest pack whose concept or
    title contains it (case and punctuation ignored)."""
    if not concept:
        return topic_of(latest) if latest else None
    want = mastery.norm(concept)
    for d in _packs(packs):
        try:
            pack = load_pack(d)
        except (OSError, ValueError):
            continue
        names = (str(pack.get("concept") or ""), str(pack.get("title") or ""))
        if want and any(want in mastery.norm(n) for n in names):
            t = topic_of(d)
            if t:
                return t
    return None


# ----------------------------------------------------------------- the dialogue
def _content(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def leaks(hint: str, target: str) -> bool:
    """True when ``hint`` holds most of the answer's content words."""
    want = _content(target)
    if len(want) < 4:
        return False
    return len(want & _content(hint)) / len(want) >= LEAK_SHARE


def questions(chat: Chat, model: str, topic: Topic) -> dict[str, str]:
    """One question per stage; a fixed question for any the model leaves out."""
    got: dict[str, Any] = {}
    try:
        got = _json_call(
            chat, model, "You are a patient Socratic tutor.",
            QUESTIONS.format(concept=topic.concept, sources=topic.sources()), 900,
        )  # fmt: skip
    except MODEL_ERRORS:
        got = {}
    out = {}
    for s in STAGES:
        q = str(got.get(s) or "").strip()
        if not 15 <= len(q) <= 500 or leaks(q, topic.target(s)):
            q = FALLBACK_Q[s].format(c=topic.concept)
        out[s] = q
    return out


def judge(
    chat: Chat, model: str, topic: Topic, stage: str, question: str,
    answer: str, history: list[str],
) -> dict[str, str]:  # fmt: skip
    """The verdict on one answer; a model failure counts as "partial"."""
    try:
        data = _json_call(
            chat, model, "You are a fair Socratic tutor.",
            TURN.format(
                concept=topic.concept, label=LABEL[stage], expect=EXPECT[stage],
                question=question,
                target=topic.target(stage)[:1500], sources=topic.sources(2500),
                history="\n".join(history) or "(none)", answer=answer[:3000],
            ),
            500, TURN_SCHEMA,
        )  # fmt: skip
    except MODEL_ERRORS:
        data = {}
    verdict = str(data.get("verdict") or "partial").strip().lower()
    if verdict not in ("got", "partial", "wrong"):
        verdict = "partial"
    hint = str(data.get("hint") or "").strip()
    if not hint or leaks(hint, topic.target(stage)):
        hint = NUDGE[stage]
    # only a wrong answer holds a wrong belief; "incomplete" is not one
    wrong = str(data.get("misconception") or "").strip() if verdict == "wrong" else ""
    return {
        "verdict": verdict,
        "misconception": wrong,
        "hint": hint,
    }


def stage(
    chat: Chat, model: str, topic: Topic, name: str, question: str,
    ask: Ask, say: Say,
) -> dict[str, Any]:  # fmt: skip
    """One stage: question, up to ``MAX_TRIES`` answers with hints, then the
    checked text when still stuck. Raises EOFError when input ends."""
    say(f"\n{LABEL[name]}\n{question}")
    history: list[str] = []
    wrong: list[str] = []
    for tries in range(1, MAX_TRIES + 1):
        answer = ask("Your reasoning ('skip' shows the answer): ").strip()
        if not answer:
            raise EOFError
        if answer.lower() == "skip":
            break
        v = judge(chat, model, topic, name, question, answer, history)
        if v["verdict"] == "got":
            say("  Yes. " + ("" if tries == 1 else "You worked it out."))
            result = "first" if tries == 1 else "hinted"
            return {"stage": name, "tries": tries, "result": result,
                    "misconceptions": wrong}  # fmt: skip
        if v["misconception"]:
            wrong.append(v["misconception"])
            say(f"  Check this belief: {v['misconception']}")
        history.append(f"- {answer[:300]} -> {v['verdict']}")
        if tries < MAX_TRIES:
            say(f"  {'Close. ' if v['verdict'] == 'partial' else ''}Hint: {v['hint']}")
    target = topic.target(name)
    say(f"  The checked answer: {target}" if target else "  (no checked text)")
    return {"stage": name, "tries": len(history), "result": "revealed",
            "misconceptions": wrong}  # fmt: skip


def score(stages: list[dict[str, Any]], explain: float | None) -> float:
    """0-10: stage points, averaged with the explain-back grade when given."""
    if not stages:
        return explain or 0.0
    pts = sum(POINTS[s["result"]] for s in stages) / (2 * len(stages)) * 10
    return round(pts if explain is None else (pts + explain) / 2, 1)


# ------------------------------------------------------------------- records
def log_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "tutor-log.jsonl"


def done_today(paths: HubPaths, pack: str, day: dt.date) -> bool:
    try:
        lines = log_path(paths).read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("pack") == pack and str(row.get("at", ""))[:10] == day.isoformat():
            return True
    return False


def record(paths: HubPaths, row: dict[str, Any], transcript: list[str]) -> Path:
    """Append the log row and write the transcript (kept out of the notes
    index: wrong answers must never ground a later pack)."""
    f = log_path(paths)
    f.parent.mkdir(parents=True, exist_ok=True)
    append_text(f, json.dumps(row) + "\n")
    out = study_dir(paths) / "tutor" / f"{row['at'][:10]}-{row['pack']}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(out, "\n".join(transcript) + "\n")
    return out
