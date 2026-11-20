# SPDX-License-Identifier: Apache-2.0
"""Which concept to study next: built-in roles plus ``~/.agents/study/curriculum.toml``.

Roles take turns day by day. Inside a role the first concept not studied yet
is taken, or, with ``rank`` (notes coverage, lower = weaker), the concept the
developer's notes cover least. When a role has no concept left, ``propose``
(the writer model) suggests one and ``embed`` (the embedding model) rejects
any suggestion whose cosine similarity to a past concept is above ``SIMILAR``.
"""

from __future__ import annotations

import math
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import study_dir

BUILTIN = Path(__file__).with_name("curriculum.toml")
SIMILAR = 0.88


@dataclass(frozen=True)
class Role:
    id: str
    title: str
    focus: str
    concepts: tuple[str, ...]


@dataclass(frozen=True)
class Pick:
    role: Role
    concept: str
    source: str  # "curriculum" | "weak-notes" | "model" | "manual"


def _read(path: Path) -> dict[str, dict[str, object]]:
    if not path.is_file():
        return {}
    return dict(tomllib.loads(path.read_text(encoding="utf-8")).get("roles") or {})


def load_roles(paths: HubPaths) -> dict[str, Role]:
    titles: dict[str, str] = {}
    focuses: dict[str, str] = {}
    concepts: dict[str, list[str]] = {}
    for path in (BUILTIN, study_dir(paths) / "curriculum.toml"):
        for rid, raw in _read(path).items():
            titles[rid] = str(raw.get("title", titles.get(rid, rid)))
            focuses[rid] = str(raw.get("focus", focuses.get(rid, "")))
            extra = raw.get("concepts")
            added = [str(c) for c in extra] if isinstance(extra, list) else []
            concepts[rid] = concepts.get(rid, []) + added
    return {
        rid: Role(rid, titles[rid], focuses[rid], tuple(concepts[rid]))
        for rid in titles
    }


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def too_similar(
    candidate: str, past: list[str], embed: Callable[[list[str]], list[list[float]]]
) -> bool:
    if not past:
        return False
    vectors = embed([candidate, *past])
    if len(vectors) != len(past) + 1:
        return False
    return any(cosine(vectors[0], v) >= SIMILAR for v in vectors[1:])


def next_concept(
    roles: dict[str, Role],
    order: list[str],
    history: list[dict[str, str]],
    propose: Callable[[Role, list[str]], str] | None = None,
    embed: Callable[[list[str]], list[list[float]]] | None = None,
    rank: Callable[[str], float] | None = None,
) -> Pick:
    unknown = [r for r in order if r not in roles]
    if unknown:
        raise ValueError(f"unknown role(s) {unknown}; known: {sorted(roles)}")
    done = {h.get("concept", "").strip().lower() for h in history}
    role = roles[order[len(history) % len(order)]]
    left = [c for c in role.concepts if c.strip().lower() not in done]
    if left:
        if rank is not None:  # stable: ties keep curriculum order
            return Pick(role, min(left, key=rank), "weak-notes")
        return Pick(role, left[0], "curriculum")
    if propose is None:
        raise ValueError(
            f"role {role.id}: every concept studied; add more in curriculum.toml"
        )
    past = [h["concept"] for h in history if h.get("concept")]
    for _ in range(4):
        candidate = propose(role, past[-60:]).strip().strip('"').strip()
        if not candidate or candidate.lower() in done:
            continue
        if embed is not None and too_similar(candidate, past[-200:], embed):
            continue
        return Pick(role, candidate, "model")
    raise ValueError(f"role {role.id}: the model proposed no new concept")
