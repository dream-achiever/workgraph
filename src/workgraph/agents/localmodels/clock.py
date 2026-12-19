# SPDX-License-Identifier: Apache-2.0
"""The computer's clock is the source of truth for "now" (ADR-0078).

Local models answer as of their training cutoff unless told otherwise: "this
year", "the latest version", ages and deadlines come out wrong. Every chat
sent through a runtime adapter gets one line in front of its system prompt
with the local date, time and UTC offset read from this machine's clock.

The clock itself lives in :mod:`workgraph.clock` (ADR-0103); these names stay
for the callers of ADR-0078.
"""

from __future__ import annotations

import datetime as dt

from workgraph import clock as _clock


def now_line(now: dt.datetime | None = None) -> str:
    return _clock.now_line(now)


def stamp(system: str, now: dt.datetime | None = None) -> str:
    """``system`` with the clock line in front (once)."""
    return _clock.stamp(system, now)
