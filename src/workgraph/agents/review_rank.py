# SPDX-License-Identifier: Apache-2.0
"""A review that shrinks the queues (plan v3 D6, ADR-0068).

``hub-review.md`` lists everything; nobody acts on 114 lines. This module
ranks the same items by **impact** (what breaks if it waits) and **age** and
returns the top few, each with the one command that resolves it.

Score = impact x (1 + min(age in days, 90) / 30). Impacts are data
(:data:`IMPACT`), so the order is explainable: a doctor error outranks a
month-old step, which outranks a fresh lesson.

Todos older than :data:`TODO_ASK_DAYS` are asked about once
(``agents todo age``): keep (stop asking), drop, or snooze for N days.
Snoozed steps leave the ranking until the snooze ends.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from workgraph.agents.context import HubPaths

TOP_N = 5
TODO_ASK_DAYS = 30
IMPACT: dict[str, int] = {
    "doctor-error": 100,
    "secret-mode": 90,
    "work-blocked": 60,
    "work-stale": 45,
    "todo": 40,
    "doctor-warn": 25,
    "lesson": 15,  # plus 5 per repeat
    "e2e-archive": 10,
}


WORK_STALE_DAYS = 3


def _age_days(stamp: str, now: float) -> float | None:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return (now - time.mktime(time.strptime(stamp[:19], fmt))) / 86400
        except ValueError:
            continue
    return None


@dataclass(frozen=True, slots=True)
class Ranked:
    kind: str
    ref: str
    text: str
    command: str
    age_days: float
    score: float

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def score(kind: str, age_days: float, bonus: int = 0) -> float:
    impact = IMPACT.get(kind, 10) + bonus
    return round(impact * (1 + min(max(age_days, 0.0), 90.0) / 30.0), 1)


def _age(stamp: str, now: float) -> float:

    age = _age_days(stamp, now) if stamp else None
    return age or 0.0


def snoozed(item: dict[str, Any], now: float) -> bool:
    until = str(item.get("snooze_until") or "")
    return bool(until) and _age(until, now) < 0


def _todos(paths: HubPaths, now: float) -> list[Ranked]:
    from workgraph.agents.todo import list_items

    out = []
    for iid, item in list_items(paths):
        if snoozed(item, now):
            continue
        age = _age(str(item.get("created", "")), now)
        command = item.get("command") or f"workgraph agents todo show {iid}"
        out.append(Ranked("todo", iid, str(item.get("title", "")), str(command),
                          round(age, 1), score("todo", age)))  # fmt: skip
    return out


def _lessons(paths: HubPaths, now: float) -> list[Ranked]:
    from workgraph.agents.lessons import list_lessons

    out = []
    for lid, e in list_lessons(paths, "pending"):
        age = _age(str(e.get("first_seen", "")), now)
        count = int(e.get("count", 1))
        out.append(Ranked(
            "lesson", lid, f"[{e.get('component', '')}] {e.get('mistake', '')}",
            "workgraph agents lessons review --group", round(age, 1),
            score("lesson", age, bonus=5 * (count - 1)),
        ))  # fmt: skip
    return out


def _work(paths: HubPaths, now: float) -> list[Ranked]:
    from workgraph.agents import worklog

    out = []
    for item in worklog.open_items(paths, everywhere=True):
        age = _age(str(item.get("updated", "")), now)
        blocked = item.get("status") == "blocked"
        if not blocked and age < WORK_STALE_DAYS:
            continue
        kind = "work-blocked" if blocked else "work-stale"
        iid = str(item.get("id", ""))
        out.append(Ranked(kind, iid, str(item.get("title", "")),
                          f"workgraph agents work claim {iid}", round(age, 1),
                          score(kind, age)))  # fmt: skip
    return out


def _doctor(findings: list[Any]) -> list[Ranked]:
    out = []
    for f in findings:
        if f.level not in ("error", "warn"):
            continue
        kind = "doctor-error" if f.level == "error" else "doctor-warn"
        out.append(Ranked(kind, f.area, f.message, f.fix or "workgraph agents doctor",
                          0.0, score(kind, 0.0)))  # fmt: skip
    return out


def _modes(paths: HubPaths) -> list[Ranked]:
    from workgraph.agents.mode_watch import check

    return [
        Ranked("secret-mode", paths.display(i.path),
               f"{i.why} is {i.actual:o}, expected {i.expected:o}",
               f"chmod {i.expected:o} '{i.path}'", 0.0, score("secret-mode", 0.0))
        for i in check(paths)
    ]  # fmt: skip


def _archive(paths: HubPaths) -> list[Ranked]:
    from workgraph.agents.skill_archive import finished_skills

    return [
        Ranked("e2e-archive", s.name, f"finished: {s.reason}",
               "workgraph agents skills archive --merged", 0.0,
               score("e2e-archive", 0.0))
        for s in finished_skills(paths)
    ]  # fmt: skip


def rank(
    paths: HubPaths,
    *,
    now: float | None = None,
    doctor_findings: list[Any] | None = None,
) -> list[Ranked]:
    """Every actionable item, highest score first. A broken source is skipped."""
    now = time.time() if now is None else now
    items: list[Ranked] = []
    sources: tuple[Callable[[], list[Ranked]], ...] = (
        lambda: _todos(paths, now),
        lambda: _lessons(paths, now),
        lambda: _work(paths, now),
        lambda: _doctor(doctor_findings or []),
        lambda: _modes(paths),
        lambda: _archive(paths),
    )
    for source in sources:
        try:
            items.extend(source())
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            continue
    return sorted(items, key=lambda r: (-r.score, -r.age_days, r.kind, r.ref))


def top_lines(items: list[Ranked], n: int = TOP_N) -> list[str]:
    return [
        f"{r.score:6.1f}  [{r.kind}] {r.text[:100]} -> `{r.command}`" for r in items[:n]
    ]


# ---- todo age (ask once) ------------------------------------------------------
def aged_todos(
    paths: HubPaths, *, now: float | None = None, days: int = TODO_ASK_DAYS
) -> list[tuple[str, dict[str, Any], float]]:
    """Open steps older than ``days`` that were never asked about."""
    from workgraph.agents.todo import list_items

    now = time.time() if now is None else now
    out = []
    for iid, item in list_items(paths):
        if item.get("age_answer") or snoozed(item, now):
            continue
        age = _age(str(item.get("created", "")), now)
        if age >= days:
            out.append((iid, item, age))
    return out


def answer_aged(
    paths: HubPaths, iid: str, answer: str, *, snooze_days: int = 14,
    now: float | None = None,
) -> str:  # fmt: skip
    """Record keep / drop / snooze for one old step; return what was done."""
    from workgraph.agents import todo

    now = time.time() if now is None else now
    if answer == "drop":
        todo.close_item(paths, iid, "dropped")
        return "dropped"
    if answer not in ("keep", "snooze"):
        raise ValueError("answer must be keep, drop or snooze")
    with todo._locked(paths) as data:
        item = data["items"].get(iid)
        if item is None:
            raise ValueError(f"no item {iid}")
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
        if answer == "keep":
            item["age_answer"] = f"keep {stamp}"
            return "kept"
        until = time.strftime(
            "%Y-%m-%d %H:%M", time.localtime(now + snooze_days * 86400)
        )
        item["snooze_until"] = until
        return f"snoozed until {until}"
