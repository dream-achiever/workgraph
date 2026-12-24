# SPDX-License-Identifier: Apache-2.0
"""The inbox item, its priority, and the merge and order rules (ADR-0109).

Priority is a class, not a score: an open defect always comes before a
decision, a decision before a step only the developer can do, then review
items, then ideas. Inside a class the oldest item comes first.

Two items are the same when they share a merge key (``todo:<id>``,
``lesson:<id>``, ``doctor:<area>:<message>``, a normalised title ...). The
merged item keeps every queue it came from and the most urgent priority.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

DEFECT, DECISION, STEP, REVIEW, IDEA = 1, 2, 3, 4, 5
PRIORITY_NAMES: dict[int, str] = {
    DEFECT: "defect",
    DECISION: "decision",
    STEP: "step",
    REVIEW: "review",
    IDEA: "idea",
}
TITLE_KEY_MIN = 16  # shorter titles are too generic to merge on


def norm(text: str) -> str:
    """Lower case, words only: the form merge keys compare."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def title_key(title: str) -> str:
    n = norm(title)
    return f"title:{n}" if len(n) >= TITLE_KEY_MIN else ""


@dataclass
class Item:
    source: str  # the queue (adapter name)
    id: str  # the id that queue's own command takes
    title: str
    priority: int
    age_days: float
    command: str  # the next exact command
    keys: tuple[str, ...] = ()  # merge keys, own key first
    sources: list[str] = field(default_factory=list)  # filled by merge
    refs: list[str] = field(default_factory=list)  # "source:id" of every member

    def __post_init__(self) -> None:
        own = f"{self.source}:{self.id}"
        self.keys = tuple(dict.fromkeys([own, *filter(None, self.keys)]))
        self.sources = self.sources or [self.source]
        self.refs = self.refs or [own]

    @property
    def key(self) -> str:
        return self.keys[0]

    @property
    def priority_name(self) -> str:
        return PRIORITY_NAMES.get(self.priority, str(self.priority))

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "source": self.source,
            "id": self.id,
            "title": self.title,
            "priority": self.priority_name,
            "rank": self.priority,
            "age_days": round(self.age_days, 1),
            "command": self.command,
            "sources": self.sources,
            "refs": self.refs,
            "keys": list(self.keys),
        }

    @classmethod
    def from_json(cls, row: dict[str, Any]) -> Item:
        return cls(
            source=str(row["source"]),
            id=str(row["id"]),
            title=str(row.get("title", "")),
            priority=int(row.get("rank", REVIEW)),
            age_days=float(row.get("age_days", 0.0)),
            command=str(row.get("command", "")),
            keys=tuple(row.get("keys") or ()),
            sources=list(row.get("sources") or []),
            refs=list(row.get("refs") or []),
        )


def order_key(item: Item) -> tuple[int, float, str, str]:
    return (item.priority, -item.age_days, item.source, item.id)


def ordered(items: Iterable[Item]) -> list[Item]:
    """Priority first, then the oldest first."""
    return sorted(items, key=order_key)


def merge(items: Iterable[Item]) -> list[Item]:
    """One item per group of items that share any merge key."""
    items = list(items)
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # a title merges items of different queues only: inside one queue the same
    # title is often a template ("Check 1 newer prod tag(s) ...") over
    # different work, so a title shared within a queue merges nothing
    seen: dict[tuple[str, str], int] = {}
    for item in items:
        for k in item.keys:
            if k.startswith("title:"):
                seen[(k, item.source)] = seen.get((k, item.source), 0) + 1
    owner: dict[str, int] = {}
    for i, item in enumerate(items):
        for k in item.keys:
            if k.startswith("title:") and seen[(k, item.source)] > 1:
                continue
            if k in owner:
                parent[find(i)] = find(owner[k])
            else:
                owner[k] = i
    groups: dict[int, list[Item]] = {}
    for i, item in enumerate(items):
        groups.setdefault(find(i), []).append(item)
    out = []
    for members in groups.values():
        members = ordered(members)
        lead = members[0]
        out.append(
            Item(
                source=lead.source,
                id=lead.id,
                title=lead.title,
                priority=lead.priority,
                age_days=max(m.age_days for m in members),
                command=lead.command,
                keys=tuple(dict.fromkeys(k for m in members for k in m.keys)),
                sources=list(dict.fromkeys(s for m in members for s in m.sources)),
                refs=list(dict.fromkeys(r for m in members for r in m.refs)),
            )
        )
    return ordered(out)


def select(
    items: Iterable[Item],
    *,
    sources: Iterable[str] = (),
    older: float | None = None,
) -> list[Item]:
    """Items from any of ``sources`` (all when empty), ``older`` days or more."""
    want = set(sources)
    return [
        i
        for i in items
        if (not want or want & set(i.sources))
        and (older is None or i.age_days >= older)
    ]
