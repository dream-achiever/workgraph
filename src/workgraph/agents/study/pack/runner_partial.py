# SPDX-License-Identifier: Apache-2.0
"""Partial study packs: save, load, adopt a stale one, carry answers over, list
and clear

Split out of :mod:`workgraph.agents.study.runner` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import (
    study_dir,
)
from workgraph.agents.study.pack.runner_pick import Log
from workgraph.agents.study.pack.runner_steps import (
    RETRY_AFTER_FAILURE as RETRY_AFTER_FAILURE,
)
from workgraph.agents.study.pack.runner_steps import (
    core_before_publish as core_before_publish,
)
from workgraph.state import write_text_atomic


def _partial_dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "partial"


def load_partial(paths: HubPaths, day: dt.date) -> dict[str, Any] | None:
    """Progress of a pack run that was killed (outline, finished answers)."""
    f = _partial_dir(paths) / f"{day.isoformat()}.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("concept"), str)
        or not isinstance(data.get("role"), str)
        or not data["concept"].strip()
    ):
        return None
    data.setdefault("source", "curriculum")
    return data


def save_partial(paths: HubPaths, day: dt.date, data: dict[str, Any]) -> None:
    d = _partial_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    write_text_atomic(d / f"{day.isoformat()}.json", json.dumps(data, indent=2) + "\n")


def adopt_stale_partial(paths: HubPaths, day: dt.date) -> dict[str, Any] | None:
    """An unfinished pack from an earlier day (at most a week old), moved to ``day``.

    Without this every new day picked a new concept and threw away the answers
    already written, so a slow laptop never finished any pack."""
    older = [d for d in partial_days(paths) if d < day and (day - d).days <= 7]
    for old_day in reversed(older):
        data = load_partial(paths, old_day)
        if data is not None:
            data.setdefault("started", old_day.isoformat())
            save_partial(paths, day, data)
            (_partial_dir(paths) / f"{old_day.isoformat()}.json").unlink(
                missing_ok=True
            )
            return data
    return None


CARRY_MIN_ANSWERS = 3  # a pack carried over from an earlier day ships with this many


def carried_over(partial: dict[str, Any], day: dt.date, log: Log) -> None:
    """Shorten an unfinished pack started on an earlier day to the answers it
    has (at least ``CARRY_MIN_ANSWERS``), in place.

    A full pack needs about 30-50 minutes of model time on mains power; on a
    laptop that is mostly unplugged every run stopped part-way, the same pack
    was resumed for days and no new concept ever reached the lock screen."""
    try:
        started = dt.date.fromisoformat(str(partial.get("started") or ""))
    except ValueError:
        return
    outline = partial.get("outline")
    if started >= day or not isinstance(outline, dict):
        return
    questions = outline.get("questions")
    if not isinstance(questions, list):
        return
    keep = max(len(partial.get("answers") or []), CARRY_MIN_ANSWERS)
    if len(questions) > keep:
        outline["questions"] = questions[:keep]
        log(
            f"started {started}: finishing with {keep} of {len(questions)} "
            "questions so a new concept comes next"
        )


def partial_days(paths: HubPaths) -> list[dt.date]:
    """Days with a saved partial, oldest first; other files (a Finder copy
    "2026-11-20 copy.json") are ignored rather than crashing the writer."""
    out = []
    for f in _partial_dir(paths).glob("*.json"):
        try:
            out.append(dt.date.fromisoformat(f.stem))
        except ValueError:
            continue
    return sorted(out)


def clear_partials(paths: HubPaths) -> None:
    for f in _partial_dir(paths).glob("*.json"):
        f.unlink(missing_ok=True)
