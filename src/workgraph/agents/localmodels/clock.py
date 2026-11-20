# SPDX-License-Identifier: Apache-2.0
"""The computer's clock is the source of truth for "now" (ADR-0078).

Local models answer as of their training cutoff unless told otherwise: "this
year", "the latest version", ages and deadlines come out wrong. Every chat
sent through a runtime adapter gets one line in front of its system prompt
with the local date, time and UTC offset read from this machine's clock.
"""

from __future__ import annotations

import datetime as dt


def now_line(now: dt.datetime | None = None) -> str:
    moment = (now or dt.datetime.now()).astimezone()
    zone = moment.tzname() or ""
    offset = moment.strftime("%z")
    offset = f"{offset[:3]}:{offset[3:]}" if offset else ""
    return (
        f"Current date and time on this computer: {moment:%A %Y-%m-%d %H:%M} "
        f"{zone} (UTC{offset}). Treat this as now: use it for today, the current "
        "year, ages, deadlines and what is latest, not your training data."
    )


def stamp(system: str, now: dt.datetime | None = None) -> str:
    """``system`` with the clock line in front (once)."""
    if system.startswith("Current date and time on this computer:"):
        return system
    line = now_line(now)
    return f"{line}\n\n{system}" if system else line
