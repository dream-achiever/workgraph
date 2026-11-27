# SPDX-License-Identifier: Apache-2.0
"""Write one incident story from one report (``stories.py``).

The model sees only the sanitised report. Without a model, or when it
fails, the report's own sections (summary, impact, root cause, fix, ...)
fill the story, so ``career stories draft --no-model`` always gives a
starting point. Either way the result is checked for leaks and unsourced
numbers before it is stored.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

from workgraph.agents.career import store, stories
from workgraph.agents.career.stories import Chat

SYSTEM = (
    "You coach a senior software engineer for behavioural and scenario "
    "interview rounds. You turn an incident report into a story they can tell. "
    "Use only facts in the report: never invent numbers, names, causes or "
    "outcomes. Keep placeholders like [redacted], [host], [id] as they are. "
    "Write as 'we' for the team's work; never claim what the engineer "
    "personally did, because the report does not say. Reply with JSON only."
)

PROMPT = """Incident report (sanitised):
---
{report}
---

Write the story as one JSON object:
- title: a short, company-free headline (under 12 words)
- context: the system and why it mattered (2-3 sentences, general terms)
- detection: how the problem was noticed (alert, user report, dashboard)
- impact: who or what was affected and how much, with numbers from the report
- hypotheses: the ideas tried and ruled out, in order, and why each was dropped
- root_cause: the actual cause, mechanism first
- mitigation: what stopped the bleeding first
- fix: the permanent fix
- prevention: what changed so it cannot repeat (tests, alerts, guards, process)
- lesson: the one lesson a senior engineer takes from it
- themes: which interview questions it answers, from: {themes}
- followups: 6 hard follow-up questions an interviewer would ask about it
  (why monitoring missed it, the trade-off of the fix, what at 10x load,
  what it cost, what you would do differently, what YOU did)
- short: the story told in about {short} words, spoken style, ending with the
  lesson; write "[my part: ...]" where the engineer must say their own role
- long: the story in about {long} words with the hypotheses and the numbers,
  same "[my part: ...]" marker
"""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{k: {"type": "string"} for k in stories.FIELDS},
        "themes": {"type": "array", "items": {"type": "string"}},
        "followups": {"type": "array", "items": {"type": "string"}},
        "short": {"type": "string"},
        "long": {"type": "string"},
    },
    "required": [*stories.FIELDS, "themes", "followups", "short", "long"],
}

_SECTIONS = {
    "context": ("summary", "context", "background", "overview"),
    "detection": ("detection", "symptom", "reported", "trigger"),
    "impact": ("impact", "business impact", "blast radius"),
    "hypotheses": ("investigation", "hypothes", "ruled out", "what we checked"),
    "root_cause": ("root cause", "cause", "why this happens", "the exact bug"),
    "mitigation": ("mitigation", "workaround", "immediate"),
    "fix": ("fix", "resolution", "the fix", "code change"),
    "prevention": ("prevention", "follow-up", "action items", "guardrail"),
    "lesson": ("lesson", "learning", "takeaway"),
}
FOLLOWUPS = (
    "Why did monitoring not catch this earlier?",
    "What exactly was your part, and what did others do?",
    "What did you try first that turned out to be wrong?",
    "What would break first at 10x the load?",
    "What did the fix cost, and what did you trade off?",
    "If it happened again tomorrow, what would you do differently?",
)


def sections(md: str) -> dict[str, str]:
    """Markdown heading (lower case) -> its text, up to the next heading."""
    out: dict[str, str] = {}
    head = ""
    buf: list[str] = []
    for ln in md.splitlines():
        m = re.match(r"^#{1,6}\s+(.*)", ln)
        if m:
            if head and buf:
                out.setdefault(head, "\n".join(buf).strip())
            head, buf = m[1].strip().lower(), []
        else:
            buf.append(ln)
    if head and buf:
        out.setdefault(head, "\n".join(buf).strip())
    return out


def _clip(text: str, n: int = 700) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def by_rule(report: str, title: str) -> dict[str, Any]:
    """A story from the report's own sections; empty where it has none."""
    secs = sections(report)
    story: dict[str, Any] = {"title": title}
    for field, keys in _SECTIONS.items():
        hit = next(
            (secs[h] for h in secs if any(h.startswith(k) for k in keys) and secs[h]),
            "",
        )
        story[field] = _clip(hit)
    story["followups"] = list(FOLLOWUPS)
    story["short"] = story["long"] = ""
    story["themes"] = list(stories.themes_of(report)) or ["hardest"]
    return story


_KEYS = "|".join([*stories.FIELDS, "themes", "followups", "short", "long"])
_SPILL = re.compile(rf'\s*\b(?:{_KEYS})"\s*:')
MY_PART = "[my part: say what YOU did]"


def unspill(text: str) -> str:
    """Cut another field's JSON a model wrote inside this one
    (``... fix":"A code change ...``)."""
    return _SPILL.split(text, maxsplit=1)[0].rstrip(' ",')


def no_claimed_part(text: str) -> str:
    """The model never says what the engineer did: its "[my part: ...]" is
    replaced by an empty placeholder for the engineer to fill."""
    return re.sub(r"\[my part:[^\]]*\]", MY_PART, text)


def by_model(chat: Chat, model: str, report: str) -> dict[str, Any]:
    from workgraph.agents.study.llm import _json_call

    data = _json_call(
        chat,
        model,
        SYSTEM,
        PROMPT.format(
            report=report[: stories.SOURCE_CAP],
            themes=", ".join(stories.THEMES),
            short=stories.TWO_MIN_WORDS,
            long=stories.FIVE_MIN_WORDS,
        ),
        3500,
        SCHEMA,
    )
    story: dict[str, Any] = {
        k: _clip(unspill(str(data.get(k) or "")), 900) for k in stories.FIELDS
    }
    story["themes"] = [
        t for t in (str(x).lower().strip() for x in data.get("themes") or [])
        if t in stories.THEMES
    ] or list(stories.themes_of(report)) or ["hardest"]  # fmt: skip
    story["followups"] = [
        _clip(str(q), 240) for q in data.get("followups") or [] if str(q).strip()
    ][:8] or list(FOLLOWUPS)
    story["themes"] = story["themes"][: stories.MAX_THEMES]
    story["short"] = no_claimed_part(unspill(str(data.get("short") or "")).strip())
    story["long"] = no_claimed_part(unspill(str(data.get("long") or "")).strip())
    return story


def draft(
    path: Path,
    private_terms: list[str],
    model: tuple[Chat, str] | None,
    now: dt.datetime,
) -> dict[str, Any]:
    """A draft story from the report at ``path`` (not yet stored)."""
    from workgraph.agents.study.llm import MODEL_ERRORS

    raw = path.read_text(encoding="utf-8", errors="replace")
    clean = stories.sanitise(raw, private_terms)
    title = stories.sanitise(stories._title(raw, path.stem), private_terms)
    story, by = None, "rule"
    if model is not None:
        try:
            story, by = by_model(model[0], model[1], clean), f"model:{model[1]}"
        except MODEL_ERRORS:
            story = None
    if story is None:
        story = by_rule(clean, title)
    for k in (*stories.FIELDS, "short", "long"):  # what the model wrote, again
        story[k] = stories.sanitise(str(story.get(k) or ""), private_terms)
    story["followups"] = [
        stories.sanitise(q, private_terms) for q in story.get("followups") or []
    ]
    story.update(
        id=store.short_id(str(path.resolve())),
        source=str(path),
        status="draft",
        my_role="",
        drafted_by=by,
        at=store.now_iso(now),
    )
    stories.check(story, clean, private_terms)
    return story


def upsert(data: dict[str, Any], story: dict[str, Any], force: bool = False) -> bool:
    """Store ``story``; an existing confirmed story is kept unless ``force``."""
    rows = data["stories"]
    for i, old in enumerate(rows):
        if old.get("id") == story["id"]:
            if old.get("status") == "confirmed" and not force:
                return False
            if old.get("my_role"):
                story["my_role"] = old["my_role"]
            rows[i] = story
            return True
    rows.append(story)
    return True
