# SPDX-License-Identifier: Apache-2.0
"""Which slot is due now, and the record of slots already delivered.

A slot is due when today is one of its days, the time is inside its window,
and it has not been delivered today. The state lives in
``~/.agents/brief/state.json`` so a run every 30 minutes delivers each slot
once per day, on the first run after the user opens the laptop.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.brief.config import DAYS, BriefConfig, Slot, parse_time
from workgraph.agents.context import HubPaths


def brief_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "brief"


def state_path(paths: HubPaths) -> Path:
    return brief_dir(paths) / "state.json"


def load_state(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(state_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(paths: HubPaths, state: dict[str, Any]) -> None:
    path = state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", "utf-8")
    tmp.replace(path)


def in_window(slot: Slot, now: dt.datetime) -> bool:
    if DAYS[now.weekday()] not in slot.days:
        return False
    return parse_time(slot.start) <= (now.hour, now.minute) <= parse_time(slot.end)


def due_slots(
    config: BriefConfig, state: dict[str, Any], now: dt.datetime
) -> list[str]:
    """Names of slots open now and not yet delivered today."""
    today = now.date().isoformat()
    done = state.get("done") or {}
    return [
        s.name for s in config.slots if in_window(s, now) and done.get(s.name) != today
    ]


def mark_done(state: dict[str, Any], names: list[str], now: dt.datetime) -> None:
    done = dict(state.get("done") or {})
    for name in names:
        done[name] = now.date().isoformat()
    state["done"] = done


def next_slot(config: BriefConfig, now: dt.datetime) -> tuple[str, dt.datetime] | None:
    """The next window start after ``now`` (for ``brief status``)."""
    best: tuple[str, dt.datetime] | None = None
    for offset in range(8):
        day = now.date() + dt.timedelta(days=offset)
        for slot in config.slots:
            if DAYS[day.weekday()] not in slot.days:
                continue
            h, m = parse_time(slot.start)
            start = dt.datetime.combine(day, dt.time(h, m))
            if start > now and (best is None or start < best[1]):
                best = (slot.name, start)
        if best:
            return best
    return best
