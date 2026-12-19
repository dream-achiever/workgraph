# SPDX-License-Identifier: Apache-2.0
"""One clock: "now" means the same thing everywhere (ADR-0078, ADR-0103).

The laptop's clock and time zone are the source of truth. Every function
takes an injectable ``now`` for tests (a naive one is read as local time).

* :func:`now` - an aware local datetime (the offset in force, so durations
  across a DST change or a time-zone change are right);
* :func:`utcnow` - an aware UTC datetime;
* :func:`today` - the local date;
* :func:`local` - the naive local wall time, exactly what ``datetime.now()``
  gave. State files written before ADR-0103 hold naive local stamps
  (``2026-12-19T15:10:08``); code that writes or compares those keeps this
  format byte for byte, through one named call instead of a bare ``now()``;
* :func:`parse` - an ISO stamp from a state file, naive (read as local) or
  aware, as an aware datetime;
* :func:`local_at` / :func:`date_at` - a POSIX timestamp (a file's mtime) as
  naive local wall time / local date, like ``fromtimestamp`` gave;
* :func:`strptime_local` - ``strptime`` for a format without a zone, as
  naive local wall time.

:func:`now_line` and :func:`stamp` put the date line in front of a local
model's system prompt (ADR-0078; ``agents.localmodels.clock`` re-exports them).
"""

from __future__ import annotations

import datetime as dt

UTC = dt.UTC


def now(at: dt.datetime | None = None) -> dt.datetime:
    """Aware local time (``at``, if given: a naive one is read as local)."""
    if at is None:
        return dt.datetime.now(UTC).astimezone()
    return at.astimezone()


def utcnow(at: dt.datetime | None = None) -> dt.datetime:
    return now(at).astimezone(UTC)


def local(at: dt.datetime | None = None) -> dt.datetime:
    """Naive local wall time: the old ``datetime.now()``, byte-compatible."""
    return now(at).replace(tzinfo=None)


def today(at: dt.datetime | None = None) -> dt.date:
    return local(at).date()


def parse(text: str) -> dt.datetime:
    """An ISO stamp as an aware datetime; a naive one is local time.
    Raises ``ValueError`` for text that is not ISO 8601."""
    got = dt.datetime.fromisoformat(text.strip())
    return got.astimezone() if got.tzinfo is None else got


def local_at(ts: float) -> dt.datetime:
    """A POSIX timestamp as naive local wall time (``fromtimestamp(ts)``)."""
    return dt.datetime.fromtimestamp(ts, UTC).astimezone().replace(tzinfo=None)


def date_at(ts: float) -> dt.date:
    """A POSIX timestamp's local date (``date.fromtimestamp(ts)``)."""
    return local_at(ts).date()


def strptime_local(text: str, fmt: str) -> dt.datetime:
    """``strptime`` of a format without a zone: naive local wall time."""
    return dt.datetime.strptime(text, fmt).replace(tzinfo=UTC).replace(tzinfo=None)


def now_line(at: dt.datetime | None = None) -> str:
    moment = now(at)
    zone = moment.tzname() or ""
    offset = moment.strftime("%z")
    offset = f"{offset[:3]}:{offset[3:]}" if offset else ""
    return (
        f"Current date and time on this computer: {moment:%A %Y-%m-%d %H:%M} "
        f"{zone} (UTC{offset}). Treat this as now: use it for today, the current "
        "year, ages, deadlines and what is latest, not your training data."
    )


def stamp(system: str, at: dt.datetime | None = None) -> str:
    """``system`` with the clock line in front (once)."""
    if system.startswith("Current date and time on this computer:"):
        return system
    line = now_line(at)
    return f"{line}\n\n{system}" if system else line
