# SPDX-License-Identifier: Apache-2.0
"""Group pending lessons so one decision covers many (plan v3 D6.2, ADR-0068).

Sixty lessons one by one is a queue nobody finishes. Lessons are grouped
without a model: first by component, then inside a component by overlap of
their distinctive words (Jaccard >= :data:`OVERLAP`, single-link). A group id
is a hash of its member ids, so it is stable while the members are.

``agents lessons groups`` lists the groups; ``agents lessons review --group``
walks them (promote all, reject all, split into single lessons, skip);
``agents lessons promote|reject --group GID`` decides a whole group at once.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from workgraph.agents.context import HubPaths

OVERLAP = 0.25
MIN_WORD = 4
_STOP = (
    "about after again agent agents also before being could does doing first from "
    "have instead into just made make more must never only other over same should "
    "since some than that their them then there these they this those through tool "
    "under until used using very what when where which while will with without "
    "would your file files run runs ran the and not use"
)
STOPWORDS = frozenset(_STOP.split(" "))
_WORD_RE = re.compile(r"[a-z][a-z0-9_-]+")


@dataclass
class Group:
    component: str
    members: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    @property
    def gid(self) -> str:
        key = "\n".join(sorted(lid for lid, _ in self.members))
        return "g" + hashlib.sha1(key.encode()).hexdigest()[:8]

    @property
    def seen(self) -> int:
        return sum(int(e.get("count", 1)) for _, e in self.members)

    @property
    def words(self) -> list[str]:
        counts: dict[str, int] = {}
        for _, e in self.members:
            for w in words(e):
                counts[w] = counts.get(w, 0) + 1
        return [w for w, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def words(entry: dict[str, Any]) -> set[str]:
    text = f"{entry.get('mistake', '')} {entry.get('fix', '')}".lower()
    return {
        w for w in _WORD_RE.findall(text) if len(w) >= MIN_WORD and w not in STOPWORDS
    }


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _finder(parent: list[int]) -> Callable[[int], int]:
    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    return find


def group_lessons(
    items: list[tuple[str, dict[str, Any]]], overlap: float = OVERLAP
) -> list[Group]:
    by_component: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for lid, e in items:
        by_component.setdefault(str(e.get("component", "")), []).append((lid, e))
    groups: list[Group] = []
    for component, members in sorted(by_component.items()):
        parent = list(range(len(members)))
        find = _finder(parent)
        bags = [words(e) for _, e in members]
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                if _jaccard(bags[i], bags[j]) >= overlap:
                    parent[find(i)] = find(j)
        clusters: dict[int, Group] = {}
        for i, member in enumerate(members):
            clusters.setdefault(find(i), Group(component)).members.append(member)
        groups.extend(clusters.values())
    return sorted(groups, key=lambda g: (-len(g.members), -g.seen, g.component))


def pending_groups(paths: HubPaths) -> list[Group]:
    from workgraph.agents.lessons import list_lessons

    return group_lessons(list_lessons(paths, "pending"))


def find_group(paths: HubPaths, gid: str) -> Group:
    for group in pending_groups(paths):
        if group.gid == gid:
            return group
    raise ValueError(
        f"no pending lesson group {gid} (list: workgraph agents lessons groups)"
    )
