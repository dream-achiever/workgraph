# SPDX-License-Identifier: Apache-2.0
"""Trim the schedule's run history (``history.jsonl``) by whole days.

Health reads a 14-day window plus 2 days before it (``health/run.py`` ``DAYS``
+ ``LOOKBACK_EXTRA``), so the history keeps ``KEEP_DAYS`` days. Until
2026-12-25 it was halved past 512 KB, which held only ~27 h. Readers are
unchanged: one file, one JSON row per run, oldest first."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path

from workgraph import clock
from workgraph.state import rewrite_text

KEEP_DAYS = 16
KEEP_BYTES = 64_000_000  # a safety cap only: past it the newer half is kept


def newer_half(text: str) -> str:
    lines = text.splitlines()
    return "\n".join(lines[len(lines) // 2 :]) + "\n"


def row_day(line: str | bytes) -> str:
    """A history row's start day (``YYYY-MM-DD``), or "" when it has none."""
    try:
        row = json.loads(line)
    except ValueError:
        return ""
    day = str(row.get("started") or "")[:10] if isinstance(row, dict) else ""
    return day if len(day) == 10 and day[4] == "-" else ""


def first_day(path: Path) -> str:
    with path.open("rb") as fh:
        return row_day(fh.readline(1 << 20))


def from_day(cutoff: str) -> Callable[[str], str]:
    """Drop the rows before the first one started on or after ``cutoff`` (the
    file is in append order: oldest first); keep every row after it."""

    def change(text: str) -> str:
        lines = text.splitlines()
        first = next(
            (i for i, ln in enumerate(lines) if row_day(ln) >= cutoff), len(lines)
        )
        kept = lines[first:]
        return "\n".join(kept) + "\n" if kept else ""

    return change


def trim(hist: Path, keep_days: int = KEEP_DAYS, keep_bytes: int = KEEP_BYTES) -> None:
    """Keep ``keep_days`` whole days. Reads only the first row, so it rewrites
    about once a day (when that row is older), under the append lock: no
    lane's line is lost (ADR-0102). Above ``keep_bytes``: the newer half."""
    if not hist.is_file():
        return
    if hist.stat().st_size > keep_bytes:
        rewrite_text(hist, newer_half)
        return
    cutoff = (clock.today() - dt.timedelta(days=keep_days)).isoformat()
    first = first_day(hist)
    if first and first < cutoff:  # a first row with no day: left alone
        rewrite_text(hist, from_day(cutoff))
