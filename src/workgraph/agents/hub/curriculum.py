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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import featurelog
from workgraph.agents.context import HubPaths
from workgraph.agents.hub.study_config import study_dir

# the built-in curriculum stays with the study feature's data (ADR-0105 move)
BUILTIN = Path(__file__).resolve().parent.parent / "study" / "curriculum.toml"
SIMILAR = 0.88


@dataclass(frozen=True)
class Role:
    id: str
    title: str
    focus: str
    concepts: tuple[str, ...]
    # which study sources (sources.toml ``topics``) fresh concepts come from
    topics: tuple[str, ...] = ("ai",)


@dataclass(frozen=True)
class Pick:
    role: Role
    concept: str
    source: str  # "curriculum" | "weak-notes" | "model" | "manual" | "fresh" | "basics"
    # dated papers behind a "fresh" concept (fresh.py); empty otherwise
    sources: tuple[dict[str, Any], ...] = field(default=())
    # a "revisit" day: the wrong mental models the learner showed (learn.py)
    notes: tuple[str, ...] = ()
    # the role's ladder tier (ladder.py): caps the pack's depth; "" = no cap
    tier: str = ""
    # why the topic gate found it off your goal (topic_gate.py); "" = on goal
    off_goal: str = ""
    # a "revisit" day: the earlier pack it recalls (recall.py); "" otherwise
    of: str = ""
    # a "best" pick (``best_pick``): why it won and the runners-up; "" otherwise
    why: str = ""
    # a "course" day (``runner.course_pick``): the course the chapter is from
    course: str = ""


def schedule(order: list[str], priority: list[str]) -> list[str]:
    """Day-by-day role order: priority roles take every other day.

    ``[a, b, c]`` with priority ``[a]`` -> ``[a, b, a, c]``. Without priority
    roles (or when every role is one) the order is unchanged.
    """
    first = [r for r in order if r in priority]
    rest = [r for r in order if r not in priority]
    if not first or not rest:
        return list(order)
    n = max(len(rest), len(first))
    out: list[str] = []
    for i in range(n):
        out += [first[i % len(first)], rest[i % len(rest)]]
    return out


def _read(path: Path) -> dict[str, dict[str, object]]:
    if not path.is_file():
        return {}
    try:
        roles = tomllib.loads(path.read_text(encoding="utf-8")).get("roles") or {}
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from None
    if not isinstance(roles, dict):
        raise ValueError(f"{path}: [roles] must be a table")
    # a hand edit like `mine = "x"` (not a table) is skipped, not a crash
    return {str(k): v for k, v in roles.items() if isinstance(v, dict)}


def load_roles(paths: HubPaths) -> dict[str, Role]:
    titles: dict[str, str] = {}
    focuses: dict[str, str] = {}
    concepts: dict[str, list[str]] = {}
    topics: dict[str, tuple[str, ...]] = {}
    for path in (BUILTIN, study_dir(paths) / "curriculum.toml"):
        for rid, raw in _read(path).items():
            titles[rid] = str(raw.get("title", titles.get(rid, rid)))
            focuses[rid] = str(raw.get("focus", focuses.get(rid, "")))
            extra = raw.get("concepts")
            added = [str(c) for c in extra] if isinstance(extra, list) else []
            concepts[rid] = concepts.get(rid, []) + added
            tops = raw.get("topics")
            if isinstance(tops, list):
                topics[rid] = tuple(str(t) for t in tops)
    return {
        rid: Role(
            rid,
            titles[rid],
            focuses[rid],
            tuple(concepts[rid]),
            topics.get(rid, ("ai",)),
        )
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


def uncovered(roles: dict[str, Role], priority: list[str], done: set[str]) -> list[str]:
    """Priority roles that still have a curriculum concept not studied."""
    return [
        r
        for r in priority
        if r in roles and any(c.strip().lower() not in done for c in roles[r].concepts)
    ]


# a role studied 1, 2 or 3 days ago scores this much worse, so the best pick
# still spreads over your goal's rounds instead of one role every day
ROLE_RECENT = (0.6, 0.3, 0.15)


def recent_penalty(role_id: str, history: list[dict[str, str]]) -> float:
    """How much worse ``role_id`` scores because it was studied lately."""
    recent = [h.get("role") for h in reversed(history[-len(ROLE_RECENT) :])]
    return next(
        (p for p, r in zip(ROLE_RECENT, recent, strict=False) if r == role_id), 0.0
    )


def best_pick(
    roles: dict[str, Role],
    pool: list[str],
    history: list[dict[str, str]],
    done: set[str],
    rank: Callable[[str], float],
    role_bonus: Callable[[str], float] | None = None,
) -> Pick | None:
    """The concept left in any ``pool`` role that helps the goal most today.

    Score (lower first) = ``rank`` (weak notes, thin goal topics, bookmark
    backing) + ``recent_penalty`` of its role - ``role_bonus`` of its role
    (an interview round tests it, weaker readiness more). Ties keep the pool
    order (the rotation's role first), then curriculum order. None when no
    pool role has a concept left."""
    rows: list[tuple[float, int, int, Role, str]] = []
    for i, rid in enumerate(dict.fromkeys(pool)):
        role = roles[rid]
        pen = recent_penalty(rid, history) - (role_bonus(rid) if role_bonus else 0.0)
        for j, c in enumerate(role.concepts):
            if c.strip().lower() not in done:
                rows.append((rank(c) + pen, i, j, role, c))
    if not rows:
        return None
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    score, _, _, role, concept = rows[0]
    nxt = "; ".join(f"{c} ({r.id}, {s:.2f})" for s, _, _, r, c in rows[1:4])
    why = f"best of {len(rows)} concept(s) left, score {score:.2f}" + (
        f"; next: {nxt}" if nxt else ""
    )
    return Pick(role, concept, "best", why=why)


@featurelog.feature("pick-concept")
def next_concept(
    roles: dict[str, Role],
    order: list[str],
    history: list[dict[str, str]],
    propose: Callable[[Role, list[str]], str] | None = None,
    embed: Callable[[list[str]], list[list[float]]] | None = None,
    rank: Callable[[str], float] | None = None,
    priority: list[str] | None = None,
    fresh: Callable[[Role, list[str]], tuple[str, list[dict[str, Any]]]] | None = None,
    basics: Callable[[set[str]], str | None] | None = None,
    fits: Callable[[Role, str], str] | None = None,
    best: bool = False,
    role_bonus: Callable[[str], float] | None = None,
) -> Pick:
    """``priority`` roles (the AI roles) get every other day while any of
    them still has a curriculum concept left; on those days the curriculum
    comes first, so the AI curriculum gets covered. Once every priority
    concept is studied the plain ``order`` rotation is used again; a role
    with nothing left asks ``fresh`` (newest papers, fresh.py) for a new
    concept, then ``propose``. News about concepts already studied improves
    their packs instead (news.py).

    ``basics`` (basics.py) returns a prerequisite you lack, or None; when it
    names one, the day teaches that as a beginner pack first.

    ``fits`` (topic_gate.py) says why a basics, fresh or proposed concept is
    off your goal ("" when it fits); such a concept is skipped. When every
    proposal is off goal the first is used, and its reason is the Pick's
    ``off_goal`` (the gate shows it) rather than no pack at all.

    ``best`` (with ``rank``): the rotation only says whether today is a
    priority-role day; the concept is then the best one left over every
    role of that kind (``best_pick``), not just the rotation's role."""

    def why(role: Role, concept: str) -> str:
        return fits(role, concept) if fits is not None else ""

    unknown = [r for r in order if r not in roles]
    if unknown:
        raise ValueError(f"unknown role(s) {unknown}; known: {sorted(roles)}")
    done = {h.get("concept", "").strip().lower() for h in history}
    pri = uncovered(roles, priority or [], done)
    days = schedule(order, pri)
    at = len(history) % len(days)
    last = history[-1].get("role") if history else None
    if days[at] == last and len(set(days)) > 1:
        at = (at + 1) % len(days)  # the schedule changed (AI covered): no repeat
    role = roles[days[at]]
    past = [h["concept"] for h in history if h.get("concept")]
    gap = basics(done) if basics is not None else None
    if gap and gap.strip().lower() not in done and not why(role, gap.strip()):
        return Pick(role, gap.strip(), "basics")
    if best and rank is not None:
        kind = [r for r in order if (r in pri) == (role.id in pri)]
        pool = [role.id] + [r for r in days[at + 1 :] + days[:at] if r in kind]
        won = best_pick(roles, pool, history, done, rank, role_bonus)
        if won is not None:
            return won
    left = [c for c in role.concepts if c.strip().lower() not in done]
    if left:
        if rank is not None:  # stable: ties keep curriculum order
            return Pick(role, min(left, key=rank), "weak-notes")
        return Pick(role, left[0], "curriculum")
    if fresh is not None and role.id in (priority or []):
        concept, sources = fresh(role, past)
        new = concept and concept.strip().lower() not in done
        similar = (
            bool(new) and embed is not None and too_similar(concept, past[-200:], embed)
        )
        if new and not similar and not why(role, concept):
            return Pick(role, concept, "fresh", tuple(sources))
    if propose is None:
        raise ValueError(
            f"role {role.id}: every concept studied; add more in curriculum.toml"
        )
    first: Pick | None = None
    for _ in range(4):
        candidate = propose(role, past[-60:]).strip().strip('"').strip()
        if not candidate or candidate.lower() in done:
            continue
        if embed is not None and too_similar(candidate, past[-200:], embed):
            continue
        reason = why(role, candidate)
        if not reason:
            return Pick(role, candidate, "model")
        first = first or Pick(role, candidate, "model", off_goal=reason)
    if first is not None:
        return first
    raise ValueError(f"role {role.id}: the model proposed no new concept")
