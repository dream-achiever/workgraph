# SPDX-License-Identifier: Apache-2.0
"""``REVISE.md``: every concept studied so far, to rebuild from memory.

Reading a concept again feels like knowing it; rebuilding it is what makes it
stay. So the page in the notes folder does not repeat answers. For each
concept, newest first, it shows one "why" question to answer aloud, then two
folded parts the learner opens only after trying: a hint (the problem the
concept solves) and the check (the four-step story and the three
cause-and-effect sentences from the pack's "Understand it first" core).

Before interviews this one page replaces preparing again: answer each "why"
in your own words, unfold to check, and open the day's note only where the
story did not come back. Built from the packs alone; no model involved.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workgraph.agents.study.llm import strs
from workgraph.agents.study.pack import understand

TITLE = "Rebuild it from memory"
HEAD = (
    f"# {TITLE}\n\n"
    "Every concept studied so far, newest first. For each one: answer the "
    "question out loud in your own words **before** opening anything. Open the "
    "hint only when stuck, then the check. Where the story does not come back, "
    "read that day's note. Rebuilding a concept from its story is what makes it "
    "stay; reading it again only feels like knowing it.\n\n"
    "Written by `workgraph agents study` from the daily packs; no model involved.\n"
)
STORY = (
    ("The problem", "problem"),
    ("The obvious fix", "naive"),
    ("Why it breaks", "breaks"),
    ("The idea", "fix"),
)


def load(packs_dir: Path) -> list[dict[str, Any]]:
    """Packs with a usable core, newest first: name, day, title, core."""
    out = []
    for f in sorted(packs_dir.glob("*/pack.json"), reverse=True):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        core = data.get("understand") if isinstance(data, dict) else None
        if not understand.usable(core):
            continue
        out.append(
            {
                "name": f.parent.name,
                "day": f.parent.name[:10],
                "title": str(data.get("title") or data.get("concept") or ""),
                "core": core,
            }
        )
    return out


def question(entry: dict[str, Any]) -> str:
    """The pack's "explain it back" question, else a why built from the title."""
    asked = str(entry["core"].get("explain_back") or "").strip()
    if asked:
        return asked
    return f"Why does {entry['title']} exist, and what breaks without it?"


def _entry(entry: dict[str, Any]) -> list[str]:
    core = entry["core"]
    text = {f: str(core.get(f) or "").strip() for _, f in STORY}
    lines = [f"## {entry['day']} · {entry['title']}", "", f"**{question(entry)}**", ""]
    if text["problem"]:
        lines += [
            "<details><summary>Hint</summary>",
            "",
            f"Start from the problem: {text['problem']}",
            "",
            "</details>",
            "",
        ]
    lines += ["<details><summary>Check your answer</summary>", ""]
    big = str(core.get("big_idea") or "").strip()
    if big:
        lines += [f"**The big idea:** {big}", ""]
    story = [(label, text[f]) for label, f in STORY if text[f]]
    lines += [f"{i}. **{label}:** {t}" for i, (label, t) in enumerate(story, 1)]
    if story:
        lines.append("")
    keep = strs(core.get("keep"))[: understand.KEEP]
    if keep:
        lines += ["**Keep these:**", "", *[f"- {k}" for k in keep], ""]
    note = f"{entry['name']}.md".replace(" ", "%20")
    lines += [f"[The day's note]({note})", "", "</details>", ""]
    return lines


def markdown(entries: list[dict[str, Any]]) -> str:
    lines = [HEAD]
    if not entries:
        lines.append("No concept has its two-minute core yet.\n")
        return "\n".join(lines)
    lines.append(f"{len(entries)} concept(s).\n")
    for e in entries:
        lines += _entry(e)
    return "\n".join(lines).rstrip() + "\n"
