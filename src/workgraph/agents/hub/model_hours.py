# SPDX-License-Identifier: Apache-2.0
"""Model hours: when background work may use local models (ADR-0087).

A developer's laptop is often charging, idle-ish and on a fast network only in
office hours; outside them it is on battery, in a bag or in use for other
things. Every automated feature that runs a local model (scheduled study
packs, evolve, career, brief summaries, job advice) waits for these hours.
Commands the developer types are not blocked unless ``applies_to`` is
``"all"`` (ADR-0089); on a work-from-home day (:mod:`.wfh`) or a holiday
(:mod:`.holidays`) nothing runs.

Set in ``~/.agents/models.json`` (absent = any time)::

    {"hours": {"from": "09:00", "to": "17:30", "days": ["mon", ..., "fri"],
               "applies_to": "background"}}

Background work is marked by ``WORKGRAPH_BACKGROUND=1`` (the job dispatcher
sets it for every step; ``--scheduled`` commands set it for themselves).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import holidays, wfh
from workgraph.state import write_text_atomic

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
BACKGROUND_ENV = "WORKGRAPH_BACKGROUND"
SCOPES = ("background", "all")  # which model work the hours hold back
_TIME_RE = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


def _hhmm(value: str) -> dt.time:
    m = _TIME_RE.fullmatch(value.strip())
    if not m:
        raise ValueError(f"model hours: {value!r} is not HH:MM (24 h)")
    return dt.time(int(m.group(1)), int(m.group(2)))


@dataclass(frozen=True)
class Hours:
    start: str = ""  # "" = any time
    end: str = ""
    days: tuple[str, ...] = field(default=WEEKDAYS[:5])
    applies_to: str = "background"  # "all" = typed commands wait too

    @property
    def any_time(self) -> bool:
        return not (self.start and self.end)

    def validate(self) -> None:
        if self.applies_to not in SCOPES:
            raise ValueError(
                f"model hours applies_to {self.applies_to!r}: use "
                + " or ".join(SCOPES)
            )
        if self.any_time:
            if self.start or self.end:
                raise ValueError("model hours: give both from and to")
            return
        _hhmm(self.start)
        _hhmm(self.end)
        if self.start == self.end:
            raise ValueError("model hours: from and to must differ")
        bad = [d for d in self.days if d not in WEEKDAYS]
        if bad or not self.days:
            raise ValueError(f"model hours days {list(bad)}: use mon..sun")

    def open_at(self, now: dt.datetime) -> bool:
        if self.any_time:
            return True
        start, end, t = _hhmm(self.start), _hhmm(self.end), now.time()
        if start < end:
            inside, began = start <= t < end, now.date()
        else:  # across midnight: it began the day before
            inside = t >= start or t < end
            began = now.date() - dt.timedelta(days=1) if t < end else now.date()
        return inside and WEEKDAYS[began.weekday()] in self.days

    def closes_at(self, now: dt.datetime) -> dt.datetime | None:
        """When the hours open at ``now`` close (None: any time, or closed)."""
        if self.any_time or not self.open_at(now):
            return None
        end = dt.datetime.combine(now.date(), _hhmm(self.end), tzinfo=now.tzinfo)
        return end if end > now else end + dt.timedelta(days=1)

    def next_open(self, now: dt.datetime) -> dt.datetime | None:
        """``now`` when open, else the next opening (None = any time)."""
        if self.any_time or self.open_at(now):
            return now
        start = _hhmm(self.start)
        for ahead in range(8):
            day = now.date() + dt.timedelta(days=ahead)
            at = dt.datetime.combine(day, start, tzinfo=now.tzinfo)
            if at > now and WEEKDAYS[day.weekday()] in self.days:
                return at
        return None

    def label(self) -> str:
        if self.any_time:
            return "any time"
        days = list(self.days)
        span = "mon-fri" if days == list(WEEKDAYS[:5]) else ",".join(days)
        return f"{self.start}-{self.end} {span}"

    def to_json(self) -> dict[str, Any]:
        if self.any_time:
            return {}
        out: dict[str, Any] = {
            "from": self.start,
            "to": self.end,
            "days": list(self.days),
        }
        if self.applies_to != "background":
            out["applies_to"] = self.applies_to
        return out


def from_raw(raw: Any) -> Hours:
    if not isinstance(raw, dict) or not raw:
        return Hours()
    days = raw.get("days")
    hours = Hours(
        start=str(raw.get("from") or "").strip(),
        end=str(raw.get("to") or "").strip(),
        days=(
            tuple(str(d).strip().lower()[:3] for d in days)
            if isinstance(days, list)
            else WEEKDAYS[:5]
        ),
        applies_to=str(raw.get("applies_to") or "background").strip().lower(),
    )
    hours.validate()
    return hours


def _settings_file(paths: HubPaths) -> Any:
    return paths.agents_dir / "models.json"


def _read(paths: HubPaths) -> dict[str, Any]:
    path = _settings_file(paths)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a JSON object")
    return data


def load(paths: HubPaths) -> Hours:
    """The configured hours. A broken setting raises (the CLI shows it);
    background callers use :func:`load_safe`."""
    return from_raw(_read(paths).get("hours"))


def load_safe(paths: HubPaths) -> Hours:
    try:
        return load(paths)
    except (OSError, ValueError):
        return Hours()


def save(paths: HubPaths, hours: Hours) -> None:
    hours.validate()
    data = _read(paths)
    if hours.any_time:
        data.pop("hours", None)
    else:
        data["hours"] = hours.to_json()
    path = _settings_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=2) + "\n")


# ---- background marking ---------------------------------------------------------
def mark_background() -> None:
    """Call from a ``--scheduled`` command: its model work obeys the hours."""
    os.environ[BACKGROUND_ENV] = "1"


def is_background() -> bool:
    return os.environ.get(BACKGROUND_ENV, "") == "1"


# A run that began inside the hours may finish its current piece of work: a
# pack or a report is not cut in half at the closing minute.
GRACE = dt.timedelta(minutes=30)
_began_open: list[dt.datetime] = []  # this process's first allowed call


def day_off(paths: HubPaths, day: dt.date) -> str:
    """``""`` on a working day, else why local models are off all ``day``
    (a work-from-home day or a holiday)."""
    if wfh.load_safe(paths).on(day):
        return wfh.reason(paths, day) or "a work-from-home day"
    return holidays.reason(paths, day)


DAYS_OFF_AHEAD = 60  # days looked at for the next working opening


def next_open(
    paths: HubPaths, now: dt.datetime | None = None, hours: Hours | None = None
) -> dt.datetime | None:
    """When model work may next run: ``now`` when the hours are open and it
    is a working day, else the hours' next opening that is not on a
    work-from-home day or a holiday (``Hours.next_open`` alone skipped
    neither: "opens Thu 09:00" on a WFH Thursday). None: none within
    ``DAYS_OFF_AHEAD`` days."""
    now = now or clock.local()
    h = hours or load_safe(paths)
    at = now
    for _ in range(DAYS_OFF_AHEAD):
        nxt = h.next_open(at)
        if nxt is None or not day_off(paths, nxt.date()):
            return nxt
        day = nxt.date() + dt.timedelta(days=1)
        at = dt.datetime.combine(day, dt.time(0), tzinfo=now.tzinfo)
    return None


def gated(paths: HubPaths) -> bool:
    """Does model work in this process need :func:`allowed` checks?"""
    return (
        is_background()
        or load_safe(paths).applies_to == "all"
        or wfh.load_safe(paths).configured
        or holidays.load_safe(paths).configured
    )


def allowed(paths: HubPaths, now: dt.datetime | None = None) -> bool:
    """May model work run now? Never on a WFH day or a holiday; outside the
    hours only the developer's own commands (unless the hours apply to all
    work)."""
    now = now or clock.local()
    if day_off(paths, now.date()):
        return False
    hours = load_safe(paths)
    if not is_background() and hours.applies_to != "all":
        return True
    if hours.open_at(now):
        if not _began_open:
            _began_open.append(now)
        return True
    return bool(_began_open) and hours.open_at(now - GRACE)


def closed_reason(paths: HubPaths, now: dt.datetime | None = None) -> str:
    """``""`` when model work may run now, else why not."""
    now = now or clock.local()
    if allowed(paths, now):
        return ""
    why = day_off(paths, now.date())
    if why:
        return why
    hours = load_safe(paths)
    nxt = next_open(paths, now, hours)
    when = f"; next {opening(nxt, now)}" if nxt else ""
    return f"outside model hours ({hours.label()}{when})"


def opening(nxt: dt.datetime, now: dt.datetime) -> str:
    """``Mon 09:00``; a week or more away also names the date (2026-12-22:
    "next Mon 09:00" on a Tuesday meant Mon 2027-01-04, after the WFH days)."""
    if (nxt.date() - now.date()).days >= 7:
        return f"{nxt:%a %Y-%m-%d %H:%M}"
    return f"{nxt:%a %H:%M}"
