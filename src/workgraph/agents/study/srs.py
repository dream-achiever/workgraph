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
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, study_dir

INTERVALS = (1, 3, 7, 14, 30, 60, 120)
GOOD, POOR = 7.0, 4.0  # quiz score thresholds (0-10)


def srs_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "srs.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(srs_path(paths))
    return data if isinstance(data.get("items"), dict) else {"items": {}}


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = srs_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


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


def due(data: dict[str, Any], day: dt.date, limit: int, exclude: str = "") -> list[str]:
    """Due items, most overdue and lowest box first; never from pack ``exclude``."""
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


def graded(data: dict[str, Any], key: str, score: float, day: dt.date) -> int:
    """An active review (quiz): returns the new box."""
    item = data["items"].setdefault(key, {"box": 0, "due": "", "seen": 0})
    box = int(item.get("box", 0))
    if score >= GOOD:
        box = min(box + 1, len(INTERVALS) - 1)
    elif score < POOR:
        box = 0
    item.update(box=box, due=_due(box, day), last=day.isoformat(), score=score)
    item["seen"] = int(item.get("seen", 0)) + 1
    return box


RATINGS = {"got": 8.0, "shaky": 5.5, "missed": 2.0}  # self-rating -> score


def due_reviewable(
    packs: Path, data: dict[str, Any], day: dt.date, limit: int, exclude: str = ""
) -> list[dict[str, Any]]:
    """Due questions whose answers have no open points (see ``reviewable``).

    A disputed answer waits until background improvement settles it, so the
    developer never rehearses an unconfirmed answer. Items of a deleted pack
    are dropped from ``data``.
    """
    from workgraph.agents.study.generate import reviewable

    out: list[dict[str, Any]] = []
    for key in due(data, day, max(limit * 4, limit + 10), exclude):
        q = question(packs, key)
        if q is None:
            data["items"].pop(key, None)  # its pack is gone
            continue
        if reviewable(q["q"]):
            out.append(q)
        if len(out) >= limit:
            break
    return out


def question(packs: Path, key: str) -> dict[str, Any] | None:
    """The stored question (with its pack title and day) for ``key``."""
    from workgraph.agents.study.packs import load_pack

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
    if not 0 <= i < len(qs):
        return None
    return {
        "key": key,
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
