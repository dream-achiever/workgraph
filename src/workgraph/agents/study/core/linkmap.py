# SPDX-License-Identifier: Apache-2.0
"""Links between daily concepts and the developer's own notes.

Built from the packs alone (no model, no cloud): each pack records the notes
chunks it was grounded in. Two concepts are related when they drew on the same
notes file. ``see_also`` lists earlier related concepts for a daily note;
``map_markdown`` draws ``MAP.md`` (Mermaid) for the notes folder: concepts on
one side, the notes files they use on the other.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

MAX_FILES = 40


def load_packs(packs: Path) -> list[dict[str, Any]]:
    out = []
    for f in sorted(packs.glob("*/pack.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append(
            {
                "name": f.parent.name,
                "day": f.parent.name[:10],
                "slug": f.parent.name[11:],
                "title": data.get("title", f.parent.name),
                "files": sorted({n["file"] for n in data.get("notes") or []}),
            }
        )
    return out


def see_also(
    packs: list[dict[str, Any]], name: str, k: int = 5
) -> list[dict[str, Any]]:
    """Earlier packs that share notes files with pack ``name``, most shared first."""
    me = next((p for p in packs if p["name"] == name), None)
    if me is None or not me["files"]:
        return []
    mine = set(me["files"])
    rows = [
        (len(mine & set(p["files"])), p)
        for p in packs
        if p["name"] != name and p["day"] <= me["day"]
    ]
    rows = [r for r in rows if r[0]]
    rows.sort(key=lambda r: (-r[0], r[1]["day"]), reverse=False)
    return [{**p, "shared": n} for n, p in rows[:k]]


def _id(prefix: str, text: str) -> str:
    """A Mermaid node id; a long path keeps a hash of the whole text, so two
    notes deep in the same folder never share an id (and look related)."""
    out = re.sub(r"[^A-Za-z0-9]", "_", text)
    if len(out) > 60:
        out = out[:50] + "_" + hashlib.sha1(text.encode()).hexdigest()[:9]
    return prefix + out


def _label(text: str) -> str:
    return text.replace('"', "'").replace("[", "(").replace("]", ")")[:60]


def map_markdown(packs: list[dict[str, Any]], out_dir: Path) -> str:
    linked = [p for p in packs if p["files"]]
    use: dict[str, int] = {}
    for p in linked:
        for f in p["files"]:
            use[f] = use.get(f, 0) + 1
    files = sorted(use, key=lambda f: -use[f])[:MAX_FILES]
    lines = [
        "# Concept map",
        "",
        "Daily concepts (left) and the notes in this folder they were grounded in "
        "(right). Concepts that share a note are related. Written by "
        "`workgraph agents study`; no model involved.",
        "",
    ]
    if not linked:
        return "\n".join([*lines, "No concept used your notes yet."]) + "\n"
    lines += ["```mermaid", "graph LR"]
    for p in linked:
        lines.append(
            f'  {_id("c_", p["name"])}["{_label(p["day"] + " " + p["title"])}"]'
        )
    for f in files:
        lines.append(f'  {_id("f_", f)}[("{_label(Path(f).name)}")]')
    for p in linked:
        for f in p["files"]:
            if f in files:
                lines.append(f"  {_id('c_', p['name'])} --> {_id('f_', f)}")
    lines += ["```", "", "## Notes most used", ""]
    for f in files:
        rel = os.path.relpath(f, out_dir).replace(" ", "%20")
        lines.append(f"- [{Path(f).name}]({rel}) — {use[f]} concept(s)")
    return "\n".join(lines) + "\n"
