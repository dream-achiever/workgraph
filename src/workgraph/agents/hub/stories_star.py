# SPDX-License-Identifier: Apache-2.0
"""Finish an incident story in your own words, and score a telling as STAR.

A drafted story (``stories_draft.py``) knows what happened from the report;
it cannot know what YOU did. ``career stories interview ID`` asks the six
questions an interviewer will ask anyway, and the answers become your part:

1. your role, from honest kinds (``ROLE_KINDS``): on call, investigator,
   owner of the fix, comms lead, owner of the follow-up, or supporting the
   team. An incident you did not resolve yourself is still a story: "my part
   was X; the team did Y" is what interviewers want to hear;
2. what you noticed first; 3. what you decided and what else you weighed;
4. the numbers you can stand behind; 5. what you would do differently;
6. which other teams were involved (this answers the cross-team question).

``star`` arranges the story as Situation, Task, Action, Result, Learning.
``star_score`` checks a spoken or typed telling the way a behavioural
interviewer listens: a short situation (at most ``SITUATION_MAX`` of the
words), actions in the first person, a result with a number, a lesson.
Pure functions, no I/O.
"""

from __future__ import annotations

import re
from typing import Any

ROLE_KINDS: dict[str, str] = {
    "on-call": "I was on call and first to respond",
    "investigator": "I led the investigation that found the cause",
    "fixer": "I owned the fix and shipped it",
    "comms": "I ran communication with the affected users and stakeholders",
    "follow-up": "I owned the follow-up that stops it happening again",
    "support": "I supported the team that resolved it",
}
QUESTIONS: tuple[tuple[str, str], ...] = (
    ("my_role", "In your own words, what did YOU do (first person, 1-3 sentences)?"),
    ("noticed", "What did you notice or check first, and why that?"),
    ("decision", "What did you decide, and what else did you consider (why not)?"),
    ("my_numbers", "Which numbers can you stand behind (impact, time to detect, "
                   "time to fix, after)? Empty if none."),
    ("differently", "What would you do differently next time?"),
    ("teams", "Which other teams were involved and how did you work with them? "
              "Empty if none."),
)  # fmt: skip
SITUATION_MAX = 0.25  # share of a telling that may go to setting the scene
_I = re.compile(r"\bI(?:'ve|'d|'m)?\s+(?!think|guess|mean|believe|feel)\w+")
_WE = re.compile(r"\b(we|our team|the team)\b", re.I)
_NUM = re.compile(r"\b\d+(?:[.,]\d+)?\s?(?:%|ms|s|sec|min|minutes|hours?|x|k|m|"
                  r"users|requests|rps|qps|days?)?\b", re.I)  # fmt: skip
_LESSON = re.compile(
    r"\b(learn(?:ed|t)?|lesson|next time|now we|since then|changed|would do|"
    r"differently|takeaway)\b",
    re.I,
)
_RESULT = re.compile(
    r"\b(result|restored|recovered|fixed|resolved|reduced|dropped|cut|back to|"
    r"no (?:more|longer)|saved|improved|down to|up to)\b",
    re.I,
)
_ACTION = re.compile(
    r"\b(I|we)\s+(?:then\s+)?(checked|found|rolled|ran|wrote|added|changed|"
    r"decided|called|paged|traced|compared|reverted|deployed|fixed|moved|split|"
    r"queried|looked|opened|asked|built|set|scaled|disabled|enabled|patched|"
    r"isolated|reproduced)\b",
    re.I,
)


def apply_answers(
    s: dict[str, Any], kind: str, answers: dict[str, str], sanitise: Any
) -> dict[str, Any]:
    """Write the interview answers into ``s`` (sanitised); returns ``s``.

    ``my_role`` starts with the honest frame of ``kind``; ``teams`` adds the
    ``cross-team`` theme."""
    if kind not in ROLE_KINDS:
        raise ValueError(f"role kind: one of {', '.join(ROLE_KINDS)}")
    clean = {k: sanitise(str(v or "").strip()) for k, v in answers.items()}
    own = clean.get("my_role", "")
    if not own:
        raise ValueError("say what YOU did (first person); that is the story")
    frame = ROLE_KINDS[kind]
    s["my_kind"] = kind
    s["my_role"] = (
        own if own.lower().startswith(frame.lower()[:12]) else (f"{frame}. {own}")
    )
    for key, _ in QUESTIONS[1:]:
        if clean.get(key):
            s[key] = clean[key]
        else:
            s.pop(key, None)
    themes = list(s.get("themes") or [])
    if clean.get("teams") and "cross-team" not in themes:
        themes.append("cross-team")
    s["themes"] = themes
    s["star"] = star(s)
    return s


def star(s: dict[str, Any]) -> dict[str, str]:
    """Situation, Task, Action, Result, Learning from the story's fields."""

    def join(*keys: str) -> str:
        return " ".join(str(s.get(k) or "").strip() for k in keys if s.get(k)).strip()

    return {
        "situation": join("context", "impact"),
        "task": join("my_role"),
        "action": join("noticed", "decision", "mitigation", "fix", "teams"),
        "result": join("my_numbers", "prevention") or join("fix"),
        "learning": join("lesson", "differently"),
    }


def model_claims(s: dict[str, Any]) -> list[str]:
    """Sentences of the model-written tellings that speak as "I": the model
    never knew your part, so each must be checked against ``my_role``."""
    out = []
    for key in ("short", "long"):
        for sent in re.split(r"(?<=[.!?])\s+", str(s.get(key) or "")):
            if _I.search(sent):
                out.append(f"{key}: {sent.strip()[:200]}")
    return out


def _sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+|\n+", text.strip()) if x.strip()]


def star_score(answer: str) -> dict[str, Any]:
    """How a behavioural interviewer hears one telling.

    ``situation_share``: words before the first action sentence; ``i_actions``
    and ``we_actions``: action sentences in each voice; ``result_number``:
    a result sentence with a number; ``lesson``: a learning said out loud.
    ``score`` 0-10 and ``tips`` (what to fix first)."""
    sents = _sentences(answer)
    total = max(1, len(answer.split()))
    first_action = next((i for i, x in enumerate(sents) if _ACTION.search(x)), None)
    before = sents[: first_action if first_action is not None else len(sents)]
    situation_share = round(sum(len(x.split()) for x in before) / total, 2)
    i_actions = sum(1 for x in sents if _ACTION.search(x) and _I.search(x))
    we_actions = sum(
        1 for x in sents if _ACTION.search(x) and _WE.search(x) and not _I.search(x)
    )
    result_number = any(_RESULT.search(x) and _NUM.search(x) for x in sents)
    lesson = bool(_LESSON.search(answer))
    checks = {
        "short situation": situation_share <= SITUATION_MAX
        and first_action is not None,
        "your actions (I)": i_actions >= 2 and i_actions >= we_actions,
        "result with a number": result_number,
        "a lesson": lesson,
    }
    tips = []
    if not checks["short situation"]:
        tips.append(
            f"set the scene in 2-3 sentences: {int(situation_share * 100)}% of the "
            "answer came before your first action"
        )
    if not checks["your actions (I)"]:
        tips.append(
            f"say what YOU did: {i_actions} action(s) with 'I' vs {we_actions} "
            "with 'we'; keep 'we' for the team's part and say so"
        )
    if not checks["result with a number"]:
        tips.append("end with the result and one number (time to fix, users, %)")
    if not checks["a lesson"]:
        tips.append("close with what you learned or changed since")
    got = sum(checks.values())
    return {
        "situation_share": situation_share,
        "i_actions": i_actions,
        "we_actions": we_actions,
        "result_number": result_number,
        "lesson": lesson,
        "checks": checks,
        "score": round(10 * got / len(checks), 1),
        "tips": tips,
    }


def star_lines(r: dict[str, Any]) -> list[str]:
    """Printable lines for a ``star_score`` result."""
    out = [f"STAR shape {r['score']}/10:"]
    out += [f"  {'x' if ok else ' '} {name}" for name, ok in r["checks"].items()]
    out += [f"  fix: {t}" for t in r["tips"]]
    return out
