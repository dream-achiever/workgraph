# SPDX-License-Identifier: Apache-2.0
"""Spaced repetition: bring old questions back at growing intervals.

Every question of every pack is an item ``<pack>#<n>`` (n from 1) in a
Leitner box. Box ``b`` is due ``INTERVALS[b]`` days after it was last seen.
A review card on the lock screen is exposure, not recall: it never moves an
item up, it only waits the item's current interval before showing it again.
Only an attempt moves it: ``study quiz``/``today``/``mock`` scores an answer
and ``study review`` takes a self-rating (got it / shaky / missed). A good one
moves the item up, a weak one keeps its box, a poor one sends it back to
box 0. State lives in ``~/.agents/study/srs.json``.

ADR-0093 §1: with the study setting ``srs_scheduler = "fsrs"`` (the default;
"leitner" goes back) callers that pass ``scheduler=scheduler(paths)`` get
FSRS-5 (``fsrs.py``): ``graded`` keeps stability, difficulty, reps, lapses and
the review day on the item and sets ``due`` from the FSRS interval. ``box``
stays, as the Leitner box nearest that interval (rising at most one box per
attempt, as in Leitner), so printing and old readers keep working. Old items
with only box/due/last migrate on their next attempt (stability from
``INTERVALS[box]``, difficulty 5). ``seen`` never touches memory state.
Callers that pass no scheduler keep the Leitner behaviour exactly.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.cards import fsrs
from workgraph.agents.study.config import config_path, read_obj, study_dir
from workgraph.state import write_text_atomic

INTERVALS = (1, 3, 7, 14, 30, 60, 120)
GOOD, POOR = 7.0, 4.0  # quiz score thresholds (0-10)
SCHEDULERS = ("fsrs", "leitner")


def scheduler(paths: HubPaths) -> str:
    """The study setting ``srs_scheduler``: "fsrs" (default) or "leitner".

    Read from the raw config file so a broken unrelated setting never stops a
    review from being recorded."""
    raw = str(read_obj(config_path(paths)).get("srs_scheduler") or "").strip()
    return raw.lower() if raw.lower() in SCHEDULERS else "fsrs"


def srs_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "srs.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(srs_path(paths))
    return data if isinstance(data.get("items"), dict) else {"items": {}}


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = srs_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=2) + "\n")


def item_id(pack: str, n: int) -> str:
    return f"{pack}#{n}"


def _due(box: int, day: dt.date) -> str:
    return (
        day + dt.timedelta(days=INTERVALS[min(box, len(INTERVALS) - 1)])
    ).isoformat()


def add_pack(data: dict[str, Any], pack: str, count: int, day: dt.date) -> None:
    """New questions start in box 0, due the next day."""
    for n in range(1, count + 1):
        data["items"].setdefault(
            item_id(pack, n), {"box": 0, "due": _due(0, day), "seen": 0}
        )


def due(
    data: dict[str, Any],
    day: dt.date,
    limit: int,
    exclude: str = "",
    *,
    scheduler: str = "leitner",
) -> list[str]:
    """Due items, most overdue and lowest box first; never from pack ``exclude``.

    FSRS: the lowest current recall probability first, then most overdue."""
    if scheduler == "fsrs":
        keys = sorted(
            (
                (retrievability(v, day), v.get("due", ""), k)
                for k, v in data["items"].items()
                if v.get("due", "9999") <= day.isoformat()
                and not k.startswith(exclude + "#")
            ),
        )
        return [k for _, _, k in keys[:limit]]
    rows = [
        (v.get("due", ""), int(v.get("box", 0)), k)
        for k, v in data["items"].items()
        if v.get("due", "9999") <= day.isoformat() and not k.startswith(exclude + "#")
    ]
    rows.sort()
    return [k for _, _, k in rows[:limit]]


def seen(data: dict[str, Any], key: str, day: dt.date) -> None:
    """Shown as a review card: same box, due again after its interval."""
    item = data["items"].setdefault(key, {"box": 0, "due": "", "seen": 0})
    item["due"] = _due(int(item.get("box", 0)), day)
    item["seen"] = int(item.get("seen", 0)) + 1
    item["last"] = day.isoformat()


def graded(
    data: dict[str, Any],
    key: str,
    score: float,
    day: dt.date,
    *,
    scheduler: str = "leitner",
) -> int:
    """An active review (quiz): returns the new box."""
    item = data["items"].setdefault(key, {"box": 0, "due": "", "seen": 0})
    if scheduler == "fsrs":
        return _graded_fsrs(item, score, day)
    box = int(item.get("box", 0))
    if score >= GOOD:
        box = min(box + 1, len(INTERVALS) - 1)
    elif score < POOR:
        box = 0
    item.update(box=box, due=_due(box, day), last=day.isoformat(), score=score)
    item["seen"] = int(item.get("seen", 0)) + 1
    return box


RATINGS = {"got": 8.0, "shaky": 5.5, "missed": 2.0}  # self-rating -> score


def _date(text: Any, fallback: dt.date) -> dt.date:
    try:
        return dt.date.fromisoformat(str(text))
    except ValueError:
        return fallback


def _ref_day(item: dict[str, Any], day: dt.date) -> dt.date:
    """The day of the item's last review (old items: last, or due - interval)."""
    if item.get("reviewed") or item.get("last"):
        return _date(item.get("reviewed") or item.get("last"), day)
    box = min(int(item.get("box", 0)), len(INTERVALS) - 1)
    return _date(item.get("due"), day) - dt.timedelta(days=INTERVALS[box])


def _stability(item: dict[str, Any]) -> float:
    if "stability" in item:
        return float(item["stability"])
    return float(INTERVALS[min(int(item.get("box", 0)), len(INTERVALS) - 1)])


def retrievability(item: dict[str, Any], day: dt.date) -> float:
    """Current recall probability of an item (old items: seeded stability)."""
    return fsrs.retrievability((day - _ref_day(item, day)).days, _stability(item))


def nearest_box(days: int) -> int:
    return min(range(len(INTERVALS)), key=lambda b: (abs(INTERVALS[b] - days), b))


def _graded_fsrs(item: dict[str, Any], score: float, day: dt.date) -> int:
    g = fsrs.grade_of_score(score)
    old_box = int(item.get("box", 0))
    known = "stability" in item or "score" in item or old_box > 0
    if known:
        state = fsrs.State(_stability(item), float(item.get("difficulty", 5.0)))
        elapsed = max(0, (day - _ref_day(item, day)).days)
        new = fsrs.review(state, g, elapsed)
    else:  # a new question: the first attempt
        new = fsrs.first(g)
    days = fsrs.interval_days(new.stability)
    box = min(nearest_box(days), old_box + 1)
    item.update(
        box=box,
        due=(day + dt.timedelta(days=days)).isoformat(),
        last=day.isoformat(),
        reviewed=day.isoformat(),
        score=score,
        stability=round(new.stability, 4),
        difficulty=round(new.difficulty, 4),
        reps=int(item.get("reps", 0)) + 1,
        lapses=int(item.get("lapses", 0)) + (1 if known and g == fsrs.AGAIN else 0),
    )
    item["seen"] = int(item.get("seen", 0)) + 1
    return box


def next_days(data: dict[str, Any], key: str, day: dt.date) -> int:
    """Days until ``key`` is due again (at least one)."""
    item = data["items"].get(key) or {}
    return max(1, (_date(item.get("due"), day) - day).days)


def due_reviewable(
    packs: Path,
    data: dict[str, Any],
    day: dt.date,
    limit: int,
    exclude: str = "",
    *,
    scheduler: str = "leitner",
    rank: Callable[[dict[str, Any]], float] | None = None,
) -> list[dict[str, Any]]:
    """Due questions whose answers have no open points (see ``reviewable``).

    A disputed answer waits until background improvement settles it, so the
    developer never rehearses an unconfirmed answer. Items of a deleted pack
    are dropped from ``data``. With ``rank`` (lower first, e.g. the mastery
    of the question's concept, ADR-0093 §1) the due candidates are reordered
    by it, stable, so equal ranks keep the scheduler's order.
    """
    from workgraph.agents.study.core import upcall

    reviewable = upcall.module("workgraph.agents.study.pack.generate").reviewable

    out: list[dict[str, Any]] = []
    pool = max(limit * 4, limit + 10)
    for key in due(data, day, pool, exclude, scheduler=scheduler):
        q = question(packs, key)
        if q is None:
            data["items"].pop(key, None)  # its pack is gone
            continue
        if reviewable(q["q"]):
            out.append(q)
        if len(out) >= limit and rank is None:
            break
    if rank is None:
        return out
    # as many as without ``rank`` (at least one when any is due, as before)
    return sorted(out, key=rank)[: max(limit, 1)]


def question(packs: Path, key: str) -> dict[str, Any] | None:
    """The stored question (with its pack title and day) for ``key``."""
    from workgraph.agents.study.core.packs import load_pack

    pack, _, n = key.rpartition("#")
    deck = pack.startswith(DECK_PREFIX)
    f = (
        deck_file(packs, pack[len(DECK_PREFIX) :])
        if deck
        else packs / pack / "pack.json"
    )
    if not n.isdigit() or not f.is_file():
        return None
    try:
        data = read_obj(f) if deck else load_pack(f)
    except (OSError, ValueError):  # a corrupt older pack drops its reviews only
        return None
    qs = [q for q in data.get("questions") or [] if isinstance(q, dict)]
    i = int(n) - 1
    if not 0 <= i < len(qs) or qs[i].get("retired"):
        return None  # a retired card: its site was dropped (siteindex.practice)
    return {
        "key": key,
        "concept": str(
            qs[i].get("concept") or data.get("concept") or data.get("title") or ""
        ),
        "from_title": data.get("title", ""),
        "from_day": str(qs[i].get("day") or "") if deck else pack[:10],
        "q": qs[i],
    }


# Decks: review cards other features write (``deck:<name>#<n>``), e.g. the
# "why it failed" notes of career coding (ADR-0088). A deck file is
# ``{"title": ..., "questions": [<pack question>, ...]}``; card n stays card n.
DECK_PREFIX = "deck:"


def deck_file(packs: Path, name: str) -> Path:
    return packs.parent / "decks" / f"{name}.json"
