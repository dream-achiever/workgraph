# SPDX-License-Identifier: Apache-2.0
"""Work-from-home days: no local-model work at all on them (ADR-0089).

Some developers may run local models only on the office machine setup (power,
network, employer policy). On a day marked as work-from-home, every local-model
call is refused: typed commands, MCP tools, delegate and background jobs alike.

Set in ``~/.agents/models.json`` (absent = never WFH, nothing changes)::

    {"wfh": {"days": ["fri"], "dates": ["2026-12-03"], "office": ["2026-12-05"]}}

``days`` repeat every week, ``dates`` are single WFH days and ``office`` are
single days that override a repeating WFH day. Past dates are dropped on save.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class Wfh:
    days: tuple[str, ...] = ()
    dates: tuple[str, ...] = ()
    office: tuple[str, ...] = ()

    @property
    def configured(self) -> bool:
        return bool(self.days or self.dates)

    def on(self, day: dt.date) -> bool:
        iso = day.isoformat()
        if iso in self.dates:
            return True
        return WEEKDAYS[day.weekday()] in self.days and iso not in self.office

    def mark(self, day: dt.date, wfh: bool) -> Wfh:
        """This config with ``day`` marked as WFH (True) or office (False)."""
        iso = day.isoformat()
        dates = {d for d in self.dates if d != iso}
        office = {d for d in self.office if d != iso}
        repeats = WEEKDAYS[day.weekday()] in self.days
        if wfh and not repeats:
            dates.add(iso)
        if not wfh and repeats:
            office.add(iso)
        return Wfh(self.days, tuple(sorted(dates)), tuple(sorted(office)))

    def pruned(self, today: dt.date) -> Wfh:
        keep = today.isoformat()
        return Wfh(
            self.days,
            tuple(d for d in self.dates if d >= keep),
            tuple(d for d in self.office if d >= keep),
        )

    def label(self) -> str:
        parts = []
        if self.days:
            parts.append("every " + ",".join(self.days))
        if self.dates:
            parts.append("on " + ", ".join(self.dates))
        if self.office:
            parts.append("office on " + ", ".join(self.office))
        return "; ".join(parts) or "none"

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in ("days", "dates", "office"):
            if getattr(self, key):
                out[key] = list(getattr(self, key))
        return out


def parse_date(value: str) -> str:
    try:
        return dt.date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise ValueError(f"wfh: {value!r} is not a date (YYYY-MM-DD)") from None


def parse_days(text: str) -> tuple[str, ...]:
    """``mon,fri`` -> ('mon', 'fri'); ``none`` or ``""`` -> ()."""
    if text.strip().lower() in ("", "none"):
        return ()
    days = tuple(d.strip().lower()[:3] for d in text.split(",") if d.strip())
    bad = [d for d in days if d not in WEEKDAYS]
    if bad:
        raise ValueError(f"wfh days {bad}: use mon..sun or none")
    return tuple(d for d in WEEKDAYS if d in days)


def from_raw(raw: Any) -> Wfh:
    if not isinstance(raw, dict):
        return Wfh()

    def items(key: str) -> list[str]:
        v = raw.get(key)
        return [str(x) for x in v] if isinstance(v, list) else []

    return Wfh(
        days=parse_days(",".join(items("days"))),
        dates=tuple(sorted({parse_date(d) for d in items("dates")})),
        office=tuple(sorted({parse_date(d) for d in items("office")})),
    )


def _file(paths: HubPaths) -> Path:
    return paths.agents_dir / "models.json"


def _read(paths: HubPaths) -> dict[str, Any]:
    path = _file(paths)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a JSON object")
    return data


def load(paths: HubPaths) -> Wfh:
    return from_raw(_read(paths).get("wfh"))


def load_safe(paths: HubPaths) -> Wfh:
    try:
        return load(paths)
    except (OSError, ValueError):
        return Wfh()


def save(paths: HubPaths, wfh: Wfh, today: dt.date | None = None) -> Wfh:
    wfh = wfh.pruned(today or dt.date.today())
    data = _read(paths)
    if wfh.to_json():
        data["wfh"] = wfh.to_json()
    else:
        data.pop("wfh", None)
    path = _file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return wfh


def reason(paths: HubPaths, day: dt.date) -> str:
    """``""`` unless ``day`` is a WFH day, else why model work is off."""
    if not load_safe(paths).on(day):
        return ""
    return (
        f"work from home on {day:%a %Y-%m-%d}: local models are off today "
        "(`workgraph agents models wfh off` if you are in the office)"
    )
