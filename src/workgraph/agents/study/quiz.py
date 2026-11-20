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

from workgraph.agents.context import HubPaths
from workgraph.agents.study import srs
from workgraph.agents.study.config import study_dir
from workgraph.agents.study.generate import Chat, _json_call

Ask = Callable[[str], str]
Say = Callable[[str], None]

GRADE = """Interview question: {q}

Reference answer (from a strong candidate):
<<<
{ref}
>>>

Candidate's answer:
<<<
{mine}
>>>

Grade the candidate like a senior interviewer. Reply with one JSON object only:
{{"score": 0-10, "good": ["what they got right, short"],
  "missed": ["important points missing or wrong, short"],
  "feedback": "2-3 sentences: how to make this a strong-hire answer"}}
An empty or off-topic answer scores 0. Do not reward length.
"""


def grade(chat: Chat, model: str, q: str, ref: str, mine: str) -> dict[str, Any]:
    if not mine.strip():
        return {"score": 0.0, "good": [], "missed": ["no answer"], "feedback": ""}
    data = _json_call(
        chat,
        model,
        "You are a fair, strict technical interviewer.",
        GRADE.format(q=q, ref=ref[:5000], mine=mine[:5000]),
        700,
    )
    try:
        score = max(0.0, min(10.0, float(data.get("score", 0))))
    except (TypeError, ValueError):
        score = 0.0
    return {
        "score": score,
        "good": [str(x) for x in data.get("good") or []][:5],
        "missed": [str(x) for x in data.get("missed") or []][:6],
        "feedback": str(data.get("feedback") or "").strip(),
    }


def pick(paths: HubPaths, current: str, day: dt.date, n: int) -> list[dict[str, Any]]:
    """Due review items first, then the current pack's questions."""
    from workgraph.agents.study.runner import packs_dir

    data = srs.load(paths)
    keys = srs.due(data, day, n)
    if current:
        pack_items = sorted(
            (k for k in data["items"] if k.startswith(current + "#")),
            key=lambda k: int(k.rpartition("#")[2]),
        )
        keys += [k for k in pack_items if k not in keys]
    out = []
    for k in keys:
        q = srs.question(packs_dir(paths), k)
        if q:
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
) -> list[dict[str, Any]]:
    data = srs.load(paths)
    log_f = study_dir(paths) / "quiz-log.jsonl"
    results = []
    for i, item in enumerate(items, 1):
        q = item["q"]
        say(
            f"\nQ{i}/{len(items)} [{q.get('level', '')}] ({item['from_title']}, "
            f"{item['from_day']})\n{q['q']}"
        )
        mine = ask("Your answer (finish with an empty line; 'skip' to skip): ")
        if mine.strip().lower() == "skip":
            continue
        verdict = grade(chat, model, q["q"], q.get("answer_md", ""), mine)
        box = srs.graded(data, item["key"], verdict["score"], day)
        srs.save(paths, data)
        say(
            f"Score {verdict['score']:.0f}/10 · next review in "
            f"{srs.INTERVALS[box]} day(s)"
        )
        for g in verdict["good"]:
            say(f"  + {g}")
        for m in verdict["missed"]:
            say(f"  - {m}")
        if verdict["feedback"]:
            say(f"  {verdict['feedback']}")
        if q.get("tldr"):
            say(f"  Model answer in one line: {q['tldr']}")
        row = {
            "at": dt.datetime.now().isoformat(timespec="seconds"),
            "key": item["key"],
            **verdict,
        }
        log_f.parent.mkdir(parents=True, exist_ok=True)
        with log_f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        results.append(row)
    return results
