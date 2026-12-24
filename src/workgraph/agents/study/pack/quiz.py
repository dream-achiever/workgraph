# SPDX-License-Identifier: Apache-2.0
"""``study quiz``: the local model asks, you answer, it scores.

Questions come from spaced repetition (due items first), then from the
current pack. The grader (the writer model) compares the typed answer with the
stored model answer and returns a 0-10 score, what was good and what was
missed. Scores move the item between Leitner boxes (``srs.graded``) and are
logged to ``~/.agents/study/quiz-log.jsonl``.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.cards import srs
from workgraph.agents.study.config import study_dir
from workgraph.agents.study.llm import MODEL_ERRORS, strs
from workgraph.agents.study.pack import mastery
from workgraph.agents.study.pack.generate import Chat, _json_call
from workgraph.state import append_text

Ask = Callable[[str], str]
Say = Callable[[str], None]

GRADE = """Interview question: {q}

Background: how a strong candidate answered {about}
<<<
{ref}
>>>

Candidate's answer:
<<<
{mine}
>>>

Grade the candidate's UNDERSTANDING like a senior interviewer, not how closely
they match the background. Reward correct reasoning: why it works, what breaks
otherwise, justified trade-offs, sound numbers. A different approach that is
correct and well argued scores as high as the background. Recited terms or
definitions without reasoning score low. Reply with one JSON object only:
{{"score": 0-10, "good": ["sound reasoning they showed, short"],
  "missed": ["wrong or missing reasoning, short"],
  "misconception": "the wrong mental model behind their mistakes, or empty",
  "feedback": "2-3 sentences: the reasoning step to fix, not facts to memorise"}}
An empty or off-topic answer scores 0. Do not reward length.
"""

GRADE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "score": {"type": "number"},
        "good": {"type": "array", "items": {"type": "string"}},
        "missed": {"type": "array", "items": {"type": "string"}},
        "misconception": {"type": "string"},
        "feedback": {"type": "string"},
    },
    "required": ["score", "good", "missed", "misconception", "feedback"],
}

VARIANT = """A learner already saw this interview question and its answer:
Question: {q}
Answer (summary): {tldr}

Write ONE new question that tests the same understanding in a situation they
have not seen: different numbers, a different system or a changed constraint,
so the old answer cannot be repeated word for word. It must need the same
reasoning. Reply with the question only, under 60 words.
"""


def variant(chat: Chat, model: str, q: dict[str, Any]) -> str:
    """A fresh scenario for a question seen before; "" when the model fails."""
    try:
        text = chat(
            model,
            "You are a senior technical interviewer.",
            VARIANT.format(q=q.get("q", ""), tldr=q.get("tldr") or "-"),
            200,
        )
    except (RuntimeError, OSError, ValueError):
        return ""
    import re

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip().strip('"')
    return text if 15 <= len(text) <= 600 else ""


def grade(
    chat: Chat, model: str, q: str, ref: str, mine: str, original: str = ""
) -> dict[str, Any]:
    """``original``: the question ``ref`` answers when ``q`` is a new variant."""
    if not mine.strip():
        return {
            "score": 0.0,
            "good": [],
            "missed": ["no answer"],
            "misconception": "",
            "feedback": "",
        }
    about = f"a related question ({original}):" if original else "this question:"
    try:
        data = _json_call(
            chat,
            model,
            "You are a fair, strict technical interviewer.",
            GRADE.format(q=q, about=about, ref=ref[:5000], mine=mine[:5000]),
            700,
            GRADE_SCHEMA,
        )
    except MODEL_ERRORS as exc:
        raise RuntimeError(f"the grader {model} gave no usable reply ({exc})") from exc
    try:
        score = max(0.0, min(10.0, float(data.get("score", 0))))
    except (TypeError, ValueError):
        score = 0.0
    return {
        "score": score,
        "good": strs(data.get("good"))[:5],
        "missed": strs(data.get("missed"))[:6],
        "misconception": str(data.get("misconception") or "").strip(),
        "feedback": str(data.get("feedback") or "").strip(),
    }


def flag_basics(paths: HubPaths, key: str, score: float, day: dt.date) -> list[str]:
    """A weak answer: the pack's unrated prerequisites become gaps (basics.py)."""
    if score >= srs.POOR:
        return []
    from workgraph.agents.study.core import basics

    data = basics.load(paths)
    flagged = basics.flag_pack(data, key.rpartition("#")[0], day)
    if flagged:
        basics.save(paths, data)
    return flagged


def pick(paths: HubPaths, current: str, day: dt.date, n: int) -> list[dict[str, Any]]:
    """Due review items first, then the current pack's questions; never an
    answer with open points (it would grade against an unconfirmed answer)."""
    from workgraph.agents.study.pack.generate import reviewable
    from workgraph.agents.study.pack.runner import packs_dir

    data = srs.load(paths)
    keys = [
        q["key"]
        for q in srs.due_reviewable(
            packs_dir(paths), data, day, n, scheduler=srs.scheduler(paths)
        )
    ]
    if current:
        pack_items = sorted(
            (k for k in data["items"] if k.startswith(current + "#")),
            key=lambda k: int(n) if (n := k.rpartition("#")[2]).isdigit() else 0,
        )
        keys += [k for k in pack_items if k not in keys]
    out = []
    for k in keys:
        q = srs.question(packs_dir(paths), k)
        if q and reviewable(q["q"]):
            out.append(q)
        if len(out) >= n:
            break
    return out


def run(
    paths: HubPaths,
    chat: Chat,
    model: str,
    items: list[dict[str, Any]],
    ask: Ask,
    say: Say,
    day: dt.date,
    mode: str = "quiz",
) -> list[dict[str, Any]]:
    data = srs.load(paths)
    log_f = study_dir(paths) / "quiz-log.jsonl"
    results = []
    for i, item in enumerate(items, 1):
        q = item["q"]
        # seen before: a new scenario, so the old answer cannot be recited
        seen = int(data["items"].get(item["key"], {}).get("seen", 0))
        asked = variant(chat, model, q) if seen else ""
        tag = " · new scenario" if asked else ""
        say(
            f"\nQ{i}/{len(items)} [{q.get('level', '')}{tag}] ({item['from_title']}, "
            f"{item['from_day']})\n{asked or q['q']}"
        )
        mine = ask(
            "Your answer: reason it out, say why (empty line ends; 'skip' skips): "
        )
        if mine.strip().lower() == "skip":
            continue
        if not mine.strip():
            # blank lines are ignored while reading, so an empty answer means
            # the input ended (Ctrl-D, no terminal): stop, record nothing
            say("\nno answer: stopped, nothing recorded")
            break
        verdict = grade(
            chat,
            model,
            asked or q["q"],
            q.get("answer_md", ""),
            mine,
            original=q["q"] if asked else "",
        )
        srs.graded(
            data, item["key"], verdict["score"], day, scheduler=srs.scheduler(paths)
        )
        srs.save(paths, data)
        mastery.observe_key(paths, item["key"], verdict["score"], mode, day)
        weak = flag_basics(paths, item["key"], verdict["score"], day)
        from workgraph.agents.study.pack.learn import note_weak

        if note_weak(
            paths, item["key"], verdict["score"], verdict["misconception"], day
        ):
            say("  This concept comes back in a revisit pack aimed at that mistake")
        say(
            f"Score {verdict['score']:.0f}/10 · next review in "
            f"{srs.next_days(data, item['key'], day)} day(s)"
        )
        for g in verdict["good"]:
            say(f"  + {g}")
        for m in verdict["missed"]:
            say(f"  - {m}")
        if verdict.get("misconception"):
            say(f"  Wrong mental model: {verdict['misconception']}")
        if verdict["feedback"]:
            say(f"  {verdict['feedback']}")
        if q.get("tldr"):
            say(f"  Model answer in one line: {q['tldr']}")
        if weak:
            say(f"  Basics to learn first (a beginner pack follows): {', '.join(weak)}")
        row = {
            "at": clock.local().isoformat(timespec="seconds"),
            "key": item["key"],
            "mode": mode,
            **({"asked": asked} if asked else {}),
            **verdict,
        }
        log_f.parent.mkdir(parents=True, exist_ok=True)
        append_text(log_f, json.dumps(row) + "\n")
        results.append(row)
    return results
