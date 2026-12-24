# SPDX-License-Identifier: Apache-2.0
"""What earlier packs already explained, so no day explains it again.

Every pack teaches its building blocks (the primer's prerequisites and
glossary) and its own concept. A later pack that needs the same block should
build on it, not explain it a second time. The ledger is read from the packs
on disk (oldest first, the first explanation wins), so it needs no state of
its own and cannot drift from what the learner actually read.

- :func:`prompt_block` tells the writer what not to explain again;
- :func:`dedupe` replaces a repeated prerequisite or glossary entry in a new
  primer with one line naming the day it was explained (models do not always
  follow the prompt; this step does not depend on them).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.study.core.basics import parse_prereqs

SECTIONS = ("Prerequisites", "Glossary")
MAX_PROMPT = 60
_BULLET = re.compile("^(\\s*[-*]\\s+)\\*\\*(.+?)\\*\\*\\s*[:\u2013\u2014-]?\\s*(.*)$")


@dataclass(frozen=True)
class Entry:
    name: str
    pack: str  # pack folder, "<day>-<slug>"
    title: str

    @property
    def day(self) -> str:
        return self.pack[:10]


def key(name: str) -> str:
    """Names that mean the same building block share a key:
    "KV cache", "KV caches" and "KV caching (key-value)" -> "kv cache"."""
    text = re.sub(r"\([^)]*\)", " ", name.lower())
    words = re.findall(r"[a-z0-9]+", text.replace("\u2011", "-"))
    out = []
    for w in words:  # a light stem: cache/caches/caching, node/nodes
        if w.endswith("ing") and len(w) > 5:
            w = w[:-3]
        elif w.endswith("s") and not w.endswith("ss") and len(w) > 3:
            w = w[:-1]
        if w.endswith("e") and len(w) > 3:
            w = w[:-1]
        out.append(w)
    return " ".join(out)


def _glossary(md: str) -> list[str]:
    m = re.search(r"^#{2,4}\s+Glossary\s*$(.*?)(?=^#{2,4}\s|\Z)", md, re.M | re.S)
    if not m:
        return []
    return [
        b.group(2).strip()
        for line in m.group(1).splitlines()
        if (b := _BULLET.match(line))
    ]


def ledger(packs: Path, before: str) -> dict[str, Entry]:
    """Building blocks and concepts explained in packs older than ``before``
    (a pack folder name or a day); key -> where it was first explained."""
    out: dict[str, Entry] = {}
    for f in sorted(packs.glob("*/pack.json")):
        name = f.parent.name
        if name >= before:
            continue
        try:
            pack = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(pack, dict):
            continue
        title = str(pack.get("title") or pack.get("concept") or name)
        md = str((pack.get("primer") or {}).get("answer_md") or "")
        prereqs = (pack.get("primer") or {}).get("prerequisites")
        names = [
            str(pack.get("concept") or title),
            *(prereqs if isinstance(prereqs, list) else parse_prereqs(md)),
            *_glossary(md),
        ]
        for n in names:
            k = key(str(n))
            if k and k not in out:
                out[k] = Entry(str(n).strip(), name, title)
    return out


def known_for(seen: dict[str, Entry], concept: str) -> dict[str, Entry]:
    """The ledger without today's own concept (a basics day explains it fully)."""
    own = key(concept)
    return {k: e for k, e in seen.items() if k != own}


def prompt_block(seen: dict[str, Entry]) -> str:
    if not seen:
        return ""
    rows = list(seen.values())[-MAX_PROMPT:]
    items = "\n".join(f"- {e.name} ({e.day})" for e in rows)
    return (
        "\nAlready explained on earlier days (the learner has read these). Do not "
        "explain them again and do not ask questions that only re-explain them: "
        "use them by name and spend the words on what is new today:\n"
        f"{items}\n"
    )


def dedupe(md: str, seen: dict[str, Entry]) -> tuple[str, list[str]]:
    """``md`` with each prerequisite or glossary entry that an earlier pack
    explained cut to one line; returns the new text and the names cut."""
    if not md or not seen:
        return md, []
    cut: list[str] = []
    out: list[str] = []
    section = ""
    for line in md.splitlines():
        head = re.match(r"^#{2,4}\s+(.+?)\s*$", line)
        if head:
            section = head.group(1).strip()
        b = _BULLET.match(line) if section in SECTIONS else None
        e = seen.get(key(b.group(2))) if b else None
        if b and e:
            cut.append(b.group(2).strip())
            line = f"{b.group(1)}**{b.group(2)}**: explained on {e.day} ({e.title})."
        out.append(line)
    return "\n".join(out) + ("\n" if md.endswith("\n") else ""), cut


def pack_names(pack: dict[str, Any]) -> str:
    """This pack's own basics, for the answer prompt (no repeats inside a pack)."""
    names = list((pack.get("primer") or {}).get("prerequisites") or [])
    big = str((pack.get("understand") or {}).get("big_idea") or "")
    if not names and not big:
        return ""
    return (
        "\nThe learner has just read this pack's basics"
        + (f" ({', '.join(names)})" if names else "")
        + (f" and its big idea: {big}" if big else "")
        + ". Build on them; do not explain them again.\n"
    )
