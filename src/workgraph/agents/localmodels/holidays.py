# SPDX-License-Identifier: Apache-2.0
"""Holidays: no local-model work at all on them, like a WFH day (ADR-0089).

A holiday is a day off: the laptop is not on the office setup, so every
local-model call is refused (typed commands, MCP tools, delegate and
background jobs alike).

Set in ``~/.agents/models.json`` (absent = no holidays, nothing changes)::

    {"holidays": {"country": "IN", "yearly": ["01-01"],
                  "dates": ["2026-12-31"], "work": ["2026-10-02"]}}

``country`` picks a built-in calendar (and, when the optional ``holidays``
Python package is installed, its calendar for that country too); ``yearly``
are ``MM-DD`` days off every year; ``dates`` are single days off; ``work``
are single days that override a holiday. Past dates are dropped on save.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths


def _easter(year: int) -> dt.date:
    """Western Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return dt.date(year, month, day)


# Built-in calendars. Fixed days repeat every year; lunar festivals move, so
# they are listed per year (add a missing or local one with ``dates``).
_FIXED: dict[str, dict[str, str]] = {
    "IN": {
        "01-26": "Republic Day",
        "08-15": "Independence Day",
        "10-02": "Gandhi Jayanti",
        "12-25": "Christmas",
    },
}
_MOVING: dict[str, dict[str, str]] = {
    "IN": {
        "2026-03-04": "Holi",
        "2026-11-08": "Diwali",
        "2027-03-22": "Holi",
        "2027-10-29": "Diwali",
        "2028-03-11": "Holi",
        "2028-10-17": "Diwali",
        "2029-03-01": "Holi",
        "2029-11-05": "Diwali",
        "2030-03-20": "Holi",
        "2030-10-26": "Diwali",
    },
}
_GOOD_FRIDAY = {"IN"}
COUNTRIES = tuple(sorted(_FIXED))


def _package_name(country: str, day: dt.date) -> str:
    """The optional ``holidays`` package's name for ``day``, if installed."""
    try:
        pkg: Any = importlib.import_module("holidays")
    except ImportError:
        return ""
    try:
        cal = pkg.country_holidays(country, years=day.year)
    except (KeyError, NotImplementedError, AttributeError):
        return ""
    return str(cal.get(day) or "")


def builtin_name(country: str, day: dt.date) -> str:
    """The holiday's name in ``country``'s calendar, or ``""``."""
    country = country.upper()
    if not country:
        return ""
    name = _MOVING.get(country, {}).get(day.isoformat()) or _FIXED.get(country, {}).get(
        f"{day:%m-%d}"
    )
    good_friday = _easter(day.year) - dt.timedelta(days=2)
    if not name and country in _GOOD_FRIDAY and day == good_friday:
        name = "Good Friday"
    return name or _package_name(country, day)


def parse_date(value: str) -> str:
    try:
        return dt.date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise ValueError(f"holidays: {value!r} is not a date (YYYY-MM-DD)") from None


def parse_yearly(value: str) -> str:
    text = value.strip()
    try:
        dt.date.fromisoformat(f"2000-{text}")  # leap year: 02-29 is valid
    except ValueError:
        raise ValueError(f"holidays: {value!r} is not MM-DD") from None
    return text


@dataclass(frozen=True)
class Holidays:
    country: str = ""
    yearly: tuple[str, ...] = ()
    dates: tuple[str, ...] = ()
    work: tuple[str, ...] = ()

    @property
    def configured(self) -> bool:
        return bool(self.country or self.yearly or self.dates)

    def name(self, day: dt.date) -> str:
        """Why ``day`` is a holiday, or ``""`` when it is not."""
        iso = day.isoformat()
        if iso in self.work:
            return ""
        if iso in self.dates:
            return "holiday"
        if f"{day:%m-%d}" in self.yearly:
            return "yearly holiday"
        return builtin_name(self.country, day)

    def on(self, day: dt.date) -> bool:
        return bool(self.name(day))

    def mark(self, day: dt.date, off: bool) -> Holidays:
        """This config with ``day`` marked as a holiday (True) or work (False)."""
        iso = day.isoformat()
        dates = {d for d in self.dates if d != iso}
        work = {d for d in self.work if d != iso}
        listed = bool(f"{day:%m-%d}" in self.yearly or builtin_name(self.country, day))
        if off and not listed:
            dates.add(iso)
        if not off and listed:
            work.add(iso)
        return Holidays(
            self.country, self.yearly, tuple(sorted(dates)), tuple(sorted(work))
        )

    def pruned(self, today: dt.date) -> Holidays:
        keep = today.isoformat()
        return Holidays(
            self.country,
            self.yearly,
            tuple(d for d in self.dates if d >= keep),
            tuple(d for d in self.work if d >= keep),
        )

    def upcoming(self, today: dt.date, days: int = 366) -> list[tuple[str, str]]:
        out = []
        for ahead in range(days):
            day = today + dt.timedelta(days=ahead)
            why = self.name(day)
            if why:
                out.append((day.isoformat(), why))
        return out

    def label(self) -> str:
        parts = []
        if self.country:
            parts.append(f"{self.country} calendar")
        if self.yearly:
            parts.append("every year on " + ", ".join(self.yearly))
        if self.dates:
            parts.append("on " + ", ".join(self.dates))
        if self.work:
            parts.append("work on " + ", ".join(self.work))
        return "; ".join(parts) or "none"

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.country:
            out["country"] = self.country
        for key in ("yearly", "dates", "work"):
            if getattr(self, key):
                out[key] = list(getattr(self, key))
        return out


def from_raw(raw: Any) -> Holidays:
    if not isinstance(raw, dict):
        return Holidays()

    def items(key: str) -> list[str]:
        v = raw.get(key)
        return [str(x) for x in v] if isinstance(v, list) else []

    return Holidays(
        country=str(raw.get("country") or "").strip().upper(),
        yearly=tuple(sorted({parse_yearly(d) for d in items("yearly")})),
        dates=tuple(sorted({parse_date(d) for d in items("dates")})),
        work=tuple(sorted({parse_date(d) for d in items("work")})),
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


def load(paths: HubPaths) -> Holidays:
    return from_raw(_read(paths).get("holidays"))


def load_safe(paths: HubPaths) -> Holidays:
    try:
        return load(paths)
    except (OSError, ValueError):
        return Holidays()


def save(paths: HubPaths, cfg: Holidays, today: dt.date | None = None) -> Holidays:
    cfg = cfg.pruned(today or dt.date.today())
    data = _read(paths)
    if cfg.to_json():
        data["holidays"] = cfg.to_json()
    else:
        data.pop("holidays", None)
    path = _file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return cfg


def reason(paths: HubPaths, day: dt.date) -> str:
    """``""`` unless ``day`` is a holiday, else why model work is off."""
    name = load_safe(paths).name(day)
    if not name:
        return ""
    return (
        f"holiday on {day:%a %Y-%m-%d} ({name}): local models are off today "
        "(`workgraph agents models holidays work` if you are working)"
    )
