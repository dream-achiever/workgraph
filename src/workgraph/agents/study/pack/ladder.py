# SPDX-License-Identifier: Apache-2.0
"""Foundation, then intermediate, then expert: one ladder per study role.

Every study role (DSA, LLD, backend/HLD, AI engineering, forward deployed,
scenario, bar raiser, ...) climbs three tiers. A pack question's level maps
to a tier (``TIER_OF``): basic -> foundation, intermediate -> intermediate,
senior and staff -> expert.

A tier is **mastered** when graded answers at that tier scored at least
``PASS`` on ``PASS_DAYS`` different days, and the latest answer there did not
fall below ``SLIP`` (a recent miss reopens it). Reading never counts; only
answers do (``quiz-log.jsonl``: quiz, today, rate, mock-from-pack).

A role's **tier** is its lowest tier not mastered. It steers three things:

- the day's new pack for that role is written no deeper than the tier
  (``depth_cap``: foundation -> fundamentals concept, questions up to
  intermediate; intermediate -> core, up to senior; expert -> no cap);
- ``study today`` serves a pack's unanswered questions in tier order, the
  role's tier and one above it first (``order``);
- ``study readiness`` and ``study ladder`` show where each role stands.

Everything is derived from files on disk (no state of its own), so it never
goes out of date and needs no migration.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from workgraph.agents.context import HubPaths

TIERS = ("foundation", "intermediate", "expert")
TIER_OF = {
    "basic": "foundation",
    "intermediate": "intermediate",
    "senior": "expert",
    "staff": "expert",
}
PASS = 7.0  # a graded answer this good counts toward mastering its tier
SLIP = 4.0  # the latest answer at a tier below this reopens it
PASS_DAYS = 2  # different days with a passing answer (spaced, not crammed)
# the deepest concept depth (questions.DEPTHS) a pack of each tier may have
DEPTH_CAP = {"foundation": "fundamentals", "intermediate": "core", "expert": "advanced"}
STRETCH = 1  # tiers above the current one ``order`` may still serve


def tier_of(level: Any) -> str:
    return TIER_OF.get(str(level or "").lower(), "intermediate")


def level_of(item: dict[str, Any] | None) -> str:
    """A question's level; ``srs.question`` wraps it as ``{"key", "q": {...}}``."""
    if not item:
        return ""
    inner = item.get("q")
    if isinstance(inner, dict):
        return str(inner.get("level") or "")
    return str(item.get("level") or "")


def depth_cap(tier: str) -> str:
    """The deepest pack depth for ``tier`` ("" = no cap, unknown tier)."""
    return DEPTH_CAP.get(tier, "")


def capped(depth: str, tier: str) -> str:
    """``depth`` lowered to the tier's cap (``questions.DEPTHS`` order)."""
    from workgraph.agents.study.pack.questions import DEPTHS

    cap = depth_cap(tier)
    if not cap or depth not in DEPTHS:
        return depth
    return DEPTHS[min(DEPTHS.index(depth), DEPTHS.index(cap))]


# -------------------------------------------------------------------- standing
def standing(rows: Iterable[tuple[str, str, float, str]]) -> dict[str, dict[str, Any]]:
    """Per role, per tier: answers, pass days, last score, mastered; plus the
    role's ``tier``. ``rows`` are ``(role, tier, score, day)`` graded answers
    in time order."""
    out: dict[str, dict[str, Any]] = {}
    for role, tier, score, day in rows:
        r = out.setdefault(role, {t: _empty() for t in TIERS})
        t = r[tier if tier in TIERS else "intermediate"]
        t["answers"] += 1
        t["last"] = score
        if score >= PASS:
            t["pass_days"] = sorted({*t["pass_days"], day})
    for r in out.values():
        for t in TIERS:
            x = r[t]
            x["mastered"] = len(x["pass_days"]) >= PASS_DAYS and (
                x["last"] is None or x["last"] >= SLIP
            )
        r["tier"] = next((t for t in TIERS if not r[t]["mastered"]), "expert")
    return out


def _empty() -> dict[str, Any]:
    return {"answers": 0, "pass_days": [], "last": None, "mastered": False}


def graded_rows(paths: HubPaths) -> list[tuple[str, str, float, str]]:
    """``(role, tier, score, day)`` for every graded answer on a pack question."""
    from workgraph.agents.study.cards import srs
    from workgraph.agents.study.pack import learn
    from workgraph.agents.study.pack.runner import packs_dir

    packs = packs_dir(paths)
    roles: dict[str, str] = {}
    levels: dict[str, str] = {}
    out = []
    for a in learn.attempts(paths):
        score = a.get("score")
        key = str(a.get("key") or "")
        if not isinstance(score, (int, float)) or key.startswith(srs.DECK_PREFIX):
            continue
        pack = key.rpartition("#")[0]
        role = learn._role_of(packs, pack, roles)
        if role in ("", "-"):
            continue
        if key not in levels:
            q = srs.question(packs, key)
            levels[key] = level_of(q)
        out.append(
            (role, tier_of(levels[key]), float(score), str(a.get("at", ""))[:10])
        )
    out.sort(key=lambda r: r[3])
    return out


def load(paths: HubPaths) -> dict[str, dict[str, Any]]:
    try:
        return standing(graded_rows(paths))
    except (OSError, ValueError):
        return {}


def role_tier(paths: HubPaths, role: str) -> str:
    """The role's tier; a role never answered starts at foundation."""
    return str(load(paths).get(role, {}).get("tier") or TIERS[0])


# ----------------------------------------------------------------------- order
def order(questions: list[dict[str, Any]], tier: str) -> list[dict[str, Any]]:
    """Questions from the role's ``tier`` up to ``STRETCH`` tiers above it,
    lowest tier first (stable within a tier), then below-tier questions (worth
    a review, not the day's new step), then the ones further above (only when
    nothing else is left: an older pack written before the ladder)."""
    at = TIERS.index(tier) if tier in TIERS else 0

    def rank(q: dict[str, Any]) -> tuple[int, int]:
        i = TIERS.index(tier_of(level_of(q)))
        if i < at:
            return (2, i)
        return (0, i) if i <= at + STRETCH else (3, i)

    return sorted(questions, key=rank)


def next_step(r: dict[str, Any]) -> str:
    """What moves a role up: the passing answers its tier still needs."""
    t = r.get("tier", TIERS[0])
    x = r.get(t) or _empty()
    if x["mastered"]:
        return "all three tiers mastered: keep it warm with mocks"
    need = max(0, PASS_DAYS - len(x["pass_days"]))
    if x["last"] is not None and x["last"] < SLIP and need == 0:
        return f"{t}: last answer {x['last']}/10 reopened it; one more pass"
    return f"{t}: {need} more passing answer day(s) (>= {PASS:g}/10)"


def line(r: dict[str, Any]) -> str:
    """``foundation ok | intermediate 1/2 | expert -``."""
    parts = []
    for t in TIERS:
        x = r.get(t) or _empty()
        mark = "ok" if x["mastered"] else (
            f"{len(x['pass_days'])}/{PASS_DAYS}" if x["answers"] else "-"
        )  # fmt: skip
        parts.append(f"{t} {mark}")
    return " | ".join(parts)


def report(paths: HubPaths, roles: list[str]) -> list[dict[str, str]]:
    """One row per role (configured or answered), for ``study ladder``."""
    data = load(paths)
    out: list[dict[str, str]] = []
    for role in [*roles, *(r for r in sorted(data) if r not in roles)]:
        r = data.get(role) or {t: _empty() for t in TIERS} | {"tier": TIERS[0]}
        out.append(
            {"role": role, "tier": str(r["tier"]), "line": line(r),
             "next": next_step(r)}
        )  # fmt: skip
    return out
