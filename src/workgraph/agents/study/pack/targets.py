# SPDX-License-Identifier: Apache-2.0
"""Prepare for the companies you are interviewing with (ADR-0077 §34).

A target is a company, a role, the interview rounds and (when known) the
interview date. Targets come from three places, the first one winning for a
company:

1. ``study target add <company> --role --date --rounds`` (``targets.json``);
2. ``career jobs`` at ``screen`` or ``loop`` (its due date is the interview);
3. jobs you applied to in your browser history (``history.py``, pages of an
   apply or thank-you step), as undated suggestions.

The active target (the soonest dated one within ``HORIZON_DAYS``, else the
newest manual or pipeline one) decides which study roles get every other
day (``priority_roles``) and appear in the rotation even when not
configured, and ``study target plan`` lays out each day up to the date:
the study concept's role, the DSA problems, the mock round and review.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, study_dir
from workgraph.state import write_text_atomic

HORIZON_DAYS = 45
ROUNDS = ("dsa", "lld", "hld", "ai", "fde", "scenario", "behavioural", "agentic")
# interview round -> study role (curriculum.toml) and mock kind (career mock)
ROLE_OF = {
    "dsa": "dsa",
    "lld": "lld",
    "hld": "backend-senior",
    "ai": "ai-engineer",
    "fde": "forward-deployed",
    "scenario": "scenario",
    "behavioural": "bar-raiser",
    "agentic": "agentic-engineering",
}
MOCK_OF = {
    "lld": "lld",
    "hld": "design",
    "ai": "ai",
    "fde": "fde",
    "scenario": "scenario",
    "behavioural": "behavioural",
    "agentic": "ai",
}
DSA_PER_DAY = 2


@dataclass
class Target:
    company: str
    role: str = ""
    date: str = ""  # interview day, YYYY-MM-DD, or ""
    rounds: list[str] = field(default_factory=list)
    source: str = "manual"  # manual | pipeline | history
    url: str = ""

    def days_left(self, today: dt.date) -> int | None:
        if not self.date:
            return None
        return (dt.date.fromisoformat(self.date) - today).days


def path(paths: HubPaths) -> Path:
    return study_dir(paths) / "targets.json"


def manual(paths: HubPaths) -> list[Target]:
    rows = read_obj(path(paths)).get("targets") or []
    keys = Target.__dataclass_fields__
    return [
        Target(**{k: v for k, v in r.items() if k in keys})
        for r in rows
        if isinstance(r, dict) and r.get("company")
    ]


def _save(paths: HubPaths, targets: list[Target]) -> None:
    p = path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        p, json.dumps({"targets": [asdict(t) for t in targets]}, indent=1) + "\n"
    )


def check_rounds(rounds: list[str]) -> list[str]:
    bad = [r for r in rounds if r not in ROUNDS]
    if bad:
        raise ValueError(f"unknown round(s) {bad}; known: {', '.join(ROUNDS)}")
    return rounds


def add(
    paths: HubPaths,
    company: str,
    role: str = "",
    date: str = "",
    rounds: list[str] | None = None,
    url: str = "",
) -> Target:
    from workgraph.agents.study.browser import history_jobs

    if not company.strip():
        raise ValueError("give the company")
    if date:
        dt.date.fromisoformat(date)
    t = Target(
        company.strip(),
        role.strip(),
        date,
        check_rounds(list(rounds or [])) or list(history_jobs.rounds_for(role)),
        "manual",
        url,
    )
    rest = [x for x in manual(paths) if x.company.lower() != t.company.lower()]
    _save(paths, [*rest, t])
    return t


def remove(paths: HubPaths, company: str) -> bool:
    now = manual(paths)
    rest = [x for x in now if x.company.lower() != company.strip().lower()]
    _save(paths, rest)
    return len(rest) != len(now)


def from_pipeline(paths: HubPaths) -> list[Target]:
    from workgraph.agents.hub import career_pipeline as pipeline
    from workgraph.agents.study.browser import history_jobs

    out = []
    for j in pipeline.load(paths)["jobs"]:
        if j.get("stage") not in ("screen", "loop"):
            continue
        role = str(j.get("title") or "")
        out.append(
            Target(
                str(j.get("company") or ""),
                role,
                str(j.get("due") or ""),
                list(history_jobs.rounds_for(role)),
                "pipeline",
                str(j.get("url") or ""),
            )
        )
    return [t for t in out if t.company]


def from_history(paths: HubPaths) -> list[Target]:
    """Jobs you applied to (an apply or thank-you page), newest first."""
    from workgraph.agents.study.browser import history, history_jobs

    seen: dict[str, Target] = {}
    for _, row in history.of_kind(history.load(paths), "job"):
        url = str(row.get("url") or "")
        applied = row.get("applied") or history.APPLIED.search(url)
        if not applied or not row.get("company"):
            continue
        key = str(row["company"]).lower()
        if key not in seen:
            role = str(row.get("role") or "")
            seen[key] = Target(
                str(row["company"]),
                role,
                "",
                list(history_jobs.rounds_for(role)),
                "history",
                url,
            )
    return list(seen.values())


def all_targets(paths: HubPaths) -> list[Target]:
    out: dict[str, Target] = {}
    for t in [*manual(paths), *from_pipeline(paths), *from_history(paths)]:
        out.setdefault(t.company.lower(), t)
    return list(out.values())


def active(paths: HubPaths, today: dt.date) -> Target | None:
    """The target study prepares for now (history suggestions never are)."""
    chosen = [t for t in all_targets(paths) if t.source != "history"]
    dated = [
        t
        for t in chosen
        if (d := t.days_left(today)) is not None and 0 <= d <= HORIZON_DAYS
    ]
    if dated:
        return min(dated, key=lambda t: t.date)
    undated = [t for t in chosen if not t.date]
    return undated[-1] if undated else None


def roles(target: Target | None, known: set[str]) -> list[str]:
    """Study roles of the target's rounds that exist in the curriculum."""
    if target is None:
        return []
    out = []
    for r in target.rounds:
        role = ROLE_OF.get(r, "")
        if role in known and role not in out:
            out.append(role)
    return out


def order_and_priority(
    paths: HubPaths,
    cfg_roles: list[str],
    cfg_priority: list[str],
    known: set[str],
    today: dt.date,
) -> tuple[list[str], list[str]]:
    """Role rotation and priority roles with the active target's rounds in."""
    want = roles(active(paths, today), known)
    if not want:
        return list(cfg_roles), list(cfg_priority)
    order = list(cfg_roles) + [r for r in want if r not in cfg_roles]
    return order, want + [r for r in cfg_priority if r not in want]


def mock_order(mocks: list[str], levels: dict[str, str] | None) -> list[str]:
    """Mock kinds for the rotation: with readiness ``levels`` (round -> level),
    the weakest kind comes every other slot and the rest take turns; without,
    the target's order."""
    from workgraph.agents.study.pack.readiness import ORDER

    if not levels or len(mocks) < 2:
        return mocks
    by_kind: dict[str, int] = {}
    for rnd, lvl in levels.items():
        kind = MOCK_OF.get(rnd)
        if kind in mocks:
            by_kind[kind] = min(by_kind.get(kind, 9), ORDER.get(lvl, 0))
    ranked = sorted(
        dict.fromkeys(mocks), key=lambda k: (by_kind.get(k, 9), mocks.index(k))
    )
    weakest, rest = ranked[0], ranked[1:]
    if not rest:
        return [weakest]
    out: list[str] = []
    for r in rest:
        out += [weakest, r]
    return out


def plan(
    target: Target,
    today: dt.date,
    days: int = 14,
    levels: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """One row per day up to the interview (or ``days``): what to practise.

    ``focus`` is the study role to read and quiz on that day (the daily pack
    alternates the target's roles with your configured ones).

    Every day: ``DSA_PER_DAY`` problems when DSA is a round, and the spaced
    review due. Mocks rotate through the rounds that have one, the weakest
    round (``levels``, from readiness) every other time; the last two days
    before the date are review and one full mock of the weakest round only,
    no new concepts."""
    left = target.days_left(today)
    total = max(1, min(days, left if left is not None and left >= 0 else days))
    mocks = mock_order([MOCK_OF[r] for r in target.rounds if r in MOCK_OF], levels)
    weakest = mocks[0] if levels and mocks else "your weakest round"
    study = [ROLE_OF[r] for r in target.rounds if r in ROLE_OF]
    rows = []
    for i in range(total):
        day = today + dt.timedelta(days=i)
        taper = left is not None and left - i <= 2
        practice = []
        if "dsa" in target.rounds:
            practice.append(
                f"{DSA_PER_DAY} DSA problems (`career coding drill`), timed"
            )
        if mocks and (taper or i % 2 == 0):  # a mock every other day
            kind = weakest if taper else mocks[(i // 2) % len(mocks)]
            practice.append(
                f"mock: {kind}"
                if kind == "your weakest round"
                else f"mock: {kind} (`career mock {kind}`)"
            )
        practice.append("spaced review (`study review`)")
        rows.append(
            {
                "day": day.isoformat(),
                "focus": (
                    "review only"
                    if taper
                    else (study[i % len(study)] if study else "-")
                ),
                "practice": practice,
            }
        )
    return rows
