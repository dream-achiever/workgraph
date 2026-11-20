# SPDX-License-Identifier: Apache-2.0
"""Spaced repetition: bring old questions back at growing intervals.

Every question of every pack is an item ``<pack>#<n>`` (n from 1) in a
Leitner box. Box ``b`` is due ``INTERVALS[b]`` days after it was last seen.
A review card on the lock screen counts as a passive pass (one box up);
``study quiz`` scores an answer: a good one moves the item up, a weak one keeps
its box, a poor one sends it back to box 0. State lives in
``~/.agents/study/srs.json``.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import study_dir

INTERVALS = (1, 3, 7, 14, 30, 60, 120)
GOOD, POOR = 7.0, 4.0  # quiz score thresholds (0-10)


def srs_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "srs.json"


def load(paths: HubPaths) -> dict[str, Any]:
    path = srs_path(paths)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data.get("items"), dict):
                return dict(data)
        except (ValueError, OSError):
            pass
    return {"items": {}}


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
    """A passive review (shown as a card): one box up."""
    item = data["items"].setdefault(key, {"box": 0, "due": "", "seen": 0})
    item["box"] = min(int(item.get("box", 0)) + 1, len(INTERVALS) - 1)
    item["due"] = _due(item["box"], day)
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


def question(packs: Path, key: str) -> dict[str, Any] | None:
    """The stored question (with its pack title and day) for ``key``."""
    pack, _, n = key.rpartition("#")
    f = packs / pack / "pack.json"
    if not n.isdigit() or not f.is_file():
        return None
    data = json.loads(f.read_text(encoding="utf-8"))
    qs = data.get("questions") or []
    i = int(n) - 1
    if not 0 <= i < len(qs):
        return None
    return {
        "key": key,
        "from_title": data.get("title", ""),
        "from_day": pack[:10],
        "q": qs[i],
    }
