# SPDX-License-Identifier: Apache-2.0
"""Tell a story out loud, then take the follow-up ladder (``stories.py``).

A drill asks one theme question the story answers, times your answer and
checks it against the story you confirmed: did you say how it was
detected, the impact with a number, the root cause, YOUR part, the
mitigation, the prevention and the lesson? Then it asks follow-ups from the
story's ladder. With two judges the whole drill is also graded on the
behavioural rubric and saved as a mock, so readiness counts it.
The checklist score schedules the story in ``career review`` (key
``story:<id>``): a weak telling comes back tomorrow.
"""

from __future__ import annotations

import datetime as dt
import random
import re
from typing import Any

from workgraph.agents.career import review, stories

CHECKLIST = (
    ("detection", "how it was detected"),
    ("impact", "the impact, with a number"),
    ("root_cause", "the root cause"),
    ("my_role", "your own part"),
    ("mitigation", "what stopped the bleeding"),
    ("prevention", "what stops it happening again"),
    ("lesson", "the lesson"),
)
KEY_WORDS = 8  # a field's most specific words an answer is checked against
KEY_HITS = 2  # how many of them it must say
_STOP = {
    *("the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with"),
    *("was", "were", "is", "are", "be", "been", "it", "its", "this", "that"),
    *("we", "our", "they", "their", "from", "by", "at", "as", "not", "but"),
    *("so", "then", "than", "into", "after", "before", "when", "which"),
    *("what", "who", "how", "why"),
}
FILLERS = ("um", "uh", "like", "basically", "actually", "you know", "kind of")


def words(text: str) -> set[str]:
    """Content words; identifiers split (``dismissalUniverseTable`` ->
    dismissal, universe, table) and cut to a stem of 6 letters."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text).replace("_", " ")
    found = re.findall(r"[a-z][a-z0-9]{2,}", text.lower())
    return {w[:6] for w in found if w not in _STOP}


def _specific(w: str) -> bool:
    """Not an adverb or a verb form: those are said in many other ways."""
    return not w.endswith(("ly", "ed", "ing", "ion")) and w not in _STOP


def key_words(text: str) -> set[str]:
    """Stems of a field's ``KEY_WORDS`` most specific words (nouns and the
    like, longest first)."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text).replace("_", " ")
    found = {w for w in re.findall(r"[a-z][a-z0-9]{2,}", text.lower()) if _specific(w)}
    ranked = sorted(found, key=lambda w: (-len(w), w))
    out: list[str] = []
    for w in ranked:
        if w[:6] not in out:
            out.append(w[:6])
    return set(out[:KEY_WORDS])


def covered(answer: str, s: dict[str, Any]) -> dict[str, bool]:
    """Checklist item -> whether the answer covers it: it says at least
    ``KEY_HITS`` of the field's key words (the impact: or one of its numbers;
    your part: a first-person sentence)."""
    said = words(answer)
    out = {}
    for key, _ in CHECKLIST:
        want = key_words(str(s.get(key) or ""))
        enough = bool(want) and len(said & want) >= min(KEY_HITS, len(want))
        if key == "impact":
            nums = stories.numbers(
                f"{s.get('impact') or ''} {s.get('detection') or ''}"
            )
            out[key] = bool(nums & stories.numbers(answer)) or enough
        elif key == "my_role":
            first = bool(re.search(r"\bI (?!think|guess|mean)\w+", answer))
            out[key] = first and (not want or bool(said & want))
        else:
            out[key] = enough
    return out


def delivery(answer: str, seconds: float) -> dict[str, Any]:
    n = len(answer.split())
    low = f" {answer.lower()} "
    return {
        "words": n,
        "seconds": round(seconds),
        "wpm": round(n / (seconds / 60)) if seconds > 5 else None,
        "fillers": sum(low.count(f" {f} ") for f in FILLERS),
        "too_long": n > stories.FIVE_MIN_WORDS * 1.2,
    }


def score(cov: dict[str, bool]) -> float:
    return round(10 * sum(cov.values()) / len(cov), 1)


def pick(
    data: dict[str, Any], day: dt.date, rv: dict[str, Any], rng: random.Random
) -> dict[str, Any] | None:
    """A due confirmed story, else the least drilled one."""
    ok = stories.of_status(data, "confirmed")
    by = {f"story:{s['id']}": s for s in ok}
    for key in review.due(rv, day, 50):
        if key in by:
            return by[key]
    if not ok:
        return None
    least = min(int(s.get("drills", 0)) for s in ok)
    return rng.choice([s for s in ok if int(s.get("drills", 0)) == least])


def record(
    paths: Any,
    data: dict[str, Any],
    s: dict[str, Any],
    cov: dict[str, bool],
    day: dt.date,
) -> float:
    """Count the drill, schedule the story, return its checklist score."""
    got = score(cov)
    s["drills"] = int(s.get("drills", 0)) + 1
    s["last_drill"] = day.isoformat()
    s["last_score"] = got
    stories.save(paths, data)
    rv = review.load(paths)
    review.schedule(rv, f"story:{s['id']}", got, day)
    review.save(paths, rv)
    return got
