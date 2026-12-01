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

# Follow-ups climb with the story: foundation (can you explain the system and
# your part), intermediate (the mechanism, the proof, the parts others fixed:
# you must explain the WHOLE incident even where you did not do the work),
# expert (trade-offs, scale, prevention design). A drill scoring >= TIER_UP
# moves the story up a tier; one below TIER_DOWN moves it down.
TIERS = ("foundation", "intermediate", "expert")
TIER_UP = 7.0
TIER_DOWN = 4.0
TIERED: dict[str, tuple[str, ...]] = {
    "foundation": (
        "In one minute: what does the system do, who uses it, and where did it break?",
        "What did normal look like, and which number told you it was not normal?",
        "What exactly was your part, and what did others do?",
        "Who did you have to involve, and why them?",
    ),
    "intermediate": (
        "Walk me through the failure step by step, from the trigger to the impact.",
        "Which hypotheses did you rule out, and with what evidence?",
        "Explain the part someone else fixed: how does it work, and why did it "
        "fix the problem?",
        "How did you prove the fix worked, and what did you watch afterwards?",
        "Why did monitoring not catch this earlier?",
    ),
    "expert": (
        "What would break first at 10x the load, and how would you design it now?",
        "What did the fix trade off, and when would you choose differently?",
        "What would have caught this before production, and what would that cost?",
        "It happens again tonight: what do you do in the first 15 minutes?",
        "If you owned the whole system, what would you change in its design?",
    ),
}


def tier_of(s: dict[str, Any]) -> str:
    t = str(s.get("tier") or "")
    return t if t in TIERS else TIERS[0]


def followups_for(s: dict[str, Any], n: int, rng: random.Random) -> list[str]:
    """``n`` follow-ups at the story's tier: the first from the tier's bank,
    the rest from the bank plus the story's own ladder (above foundation)."""
    if n <= 0:
        return []
    tier = tier_of(s)
    bank = list(TIERED[tier])
    first = rng.choice(bank)
    pool = [q for q in bank if q != first]
    if tier != "foundation":
        pool += [str(q) for q in s.get("followups") or [] if str(q) not in bank]
    return [first, *rng.sample(pool, min(len(pool), n - 1))]


def next_tier(tier: str, got: float) -> str:
    i = TIERS.index(tier) if tier in TIERS else 0
    if got >= TIER_UP:
        i = min(i + 1, len(TIERS) - 1)
    elif got < TIER_DOWN:
        i = max(i - 1, 0)
    return TIERS[i]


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
    s["tier"] = next_tier(tier_of(s), got)
    s["drills"] = int(s.get("drills", 0)) + 1
    s["last_drill"] = day.isoformat()
    s["last_score"] = got
    stories.save(paths, data)
    rv = review.load(paths)
    review.schedule(rv, f"story:{s['id']}", got, day)
    review.save(paths, rv)
    review.record(paths, f"story:{s['id']}", got, day)
    return got
