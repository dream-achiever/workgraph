# SPDX-License-Identifier: Apache-2.0
"""Incident and behavioural concepts are taught for the STAR round.

A goal of the daily pack is "discuss production incidents in STAR format".
A pack about incident command, postmortems or on-call that teaches only the
mechanics leaves the interview half out: how to tell YOUR incident as
Situation, Task, Action, Result (+ Learning), with the follow-ups a
bar-raiser asks. This module says when a concept is one of those
(``applies``), what the primer must add (``PRIMER_EXTRA``), and makes one
question a STAR question (``ensure_question``). The learner's own stories
live in ``workgraph agents career stories`` (drill: ``... stories drill``).
"""

from __future__ import annotations

import re
from typing import Any

from workgraph.agents.hub import feature_hooks

_INCIDENT = re.compile(
    r"\b(incident|outage|post[\s-]?mortem|on[\s-]?call|sev[\s-]?\d|"
    r"root[\s-]cause|rca|blameless|war[\s-]?room|escalation|star\b|"
    r"behaviou?ral|bar[\s-]?raiser|leadership principle)",
    re.I,
)
_ASKS_STAR = re.compile(
    r"\bSTAR\b|tell (me|us) about a time|walk (me|us) through", re.I
)

DRILL = "workgraph agents career stories drill"

PRIMER_EXTRA = """
This concept comes up in behavioural and incident rounds. Add one more section:
- "### Tell it in an interview (STAR)": how to tell a real incident about it as
  **Situation** (system, scale, impact on users), **Task** (your role and what
  had to be true), **Action** (what YOU did, in order, and why each step),
  **Result** (measured: time to detect, time to recover, users affected) and
  **Learning** (the change that stops it happening again, blameless). Give one
  short worked example clearly marked "Example (not a real incident)", then the
  3 follow-ups a bar-raiser asks ("what would you do differently", "how did you
  know it was fixed", "what did you change so it cannot recur").
"""

QUESTION = (
    "Tell me about a production incident you handled that involved {concept}: "
    "use STAR (Situation, Task, Action, Result) and end with what you changed "
    "so it cannot happen again. What would you do differently?"
)


def applies(concept: str) -> bool:
    return bool(_INCIDENT.search(concept or ""))


def primer_extra(concept: str) -> str:
    return PRIMER_EXTRA if applies(concept) else ""


def ensure_question(
    concept: str, questions: list[dict[str, Any]], levels: tuple[str, ...]
) -> list[dict[str, Any]]:
    """The last question is a STAR question when the concept needs one and no
    question asks for a story yet (the count of questions never changes)."""
    if not applies(concept) or not questions:
        return questions
    if any(_ASKS_STAR.search(str(q.get("q") or "")) for q in questions):
        return questions
    out = [dict(q) for q in questions]
    out[-1] = {
        **out[-1],
        "q": QUESTION.format(concept=concept.split(":")[0].strip()),
        "level": levels[-1] if levels else out[-1].get("level", "senior"),
        "star": True,
    }
    return out


def drill_line(pack: dict[str, Any]) -> str:
    """One line under an incident pack: practise it with your own story."""
    if not applies(str(pack.get("concept") or "")):
        return ""
    return f"Practise this with your own incident: `{DRILL}`."


# ------------------------------------------------------------ your own story
INTERVIEW = "workgraph agents career stories interview {id}"
ADD = "workgraph agents career stories add"
STAR_PARTS = ("situation", "task", "action", "result", "learning")
STAR_TITLE = "Tell it as STAR, with your own story"


def _overlap(concept: str, s: dict[str, Any]) -> int:
    stories = feature_hooks.load("career.stories")
    from workgraph.agents.study import siteindex_terms as terms

    want = set(terms.words(concept))
    have = set(terms.words(stories.story_text(s) + " " + str(s.get("title") or "")))
    have |= set(terms.words(" ".join(str(t) for t in s.get("themes") or [])))
    return len(want & have)


def pick_story(concept: str, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Your story that fits ``concept`` best: never one that still names a
    private term; a confirmed story before a draft, then the most shared
    words, then the newest."""
    ok = [s for s in rows if not s.get("leaks") and s.get("status") != "archived"]
    if not ok:
        return None
    return max(
        ok,
        key=lambda s: (
            s.get("status") == "confirmed",
            _overlap(concept, s),
            str(s.get("at") or ""),
        ),
    )


def from_story(s: dict[str, Any], private_terms: list[str]) -> dict[str, Any]:
    """The STAR block of a pack, from story ``s`` (sanitised again: the notes
    leave this Mac). A part the story lacks says how to add it."""
    stories = feature_hooks.load("career.stories")
    from workgraph.agents.hub import stories_star

    raw = s.get("star")
    star_: dict[str, Any] = raw if isinstance(raw, dict) else stories_star.star(s)
    sid = str(s.get("id") or "")[:8]
    parts = {
        k: stories.sanitise(" ".join(str(star_.get(k) or "").split()), private_terms)
        for k in STAR_PARTS
    }
    todo = []
    if not parts["task"]:
        todo.append(f"say what YOUR part was: `{INTERVIEW.format(id=sid)}`")
    if not parts["result"]:
        todo.append("add a result you can measure (time to recover, users affected)")
    return {
        "id": sid,
        "title": stories.sanitise(str(s.get("title") or ""), private_terms),
        "status": str(s.get("status") or "draft"),
        **parts,
        "followups": [
            stories.sanitise(str(f), private_terms) for f in (s.get("followups") or [])
        ][:3],
        "todo": todo,
    }


def own_story(paths: Any, concept: str) -> dict[str, Any]:
    """The STAR block for an incident pack, or ``{"todo": [...]}`` when you
    have no story yet; ``{}`` when the concept is not an incident topic."""
    if not applies(concept):
        return {}
    stories = feature_hooks.load("career.stories")
    from workgraph.agents.hub import career_config as config

    try:
        rows = stories.load(paths)["stories"]
        terms_ = list(config.load(paths).private_terms)
    except (OSError, ValueError) as exc:
        return {"todo": [f"career stories not read ({exc})"]}
    s = pick_story(concept, rows)
    if s is None:
        return {"todo": [f"write one incident story first: `{ADD}`"]}
    return from_story(s, terms_)


def story_markdown(block: dict[str, Any]) -> str:
    """The pack section that tells your story as STAR; "" without one."""
    if not block:
        return ""
    lines: list[str] = []
    if block.get("title"):
        lines += [
            f"Your story: **{block['title']}** ({block.get('status', 'draft')})",
            "",
        ]
    for k in STAR_PARTS:
        if block.get(k):
            lines.append(f"- **{k.capitalize()}:** {block[k]}")
    if block.get("followups"):
        lines += ["", "Follow-ups to be ready for:"]
        lines += [f"- {f}" for f in block["followups"]]
    if block.get("todo"):
        lines += ["", "To finish it:"] + [f"- {t}" for t in block["todo"]]
    return "\n".join(lines).strip()
