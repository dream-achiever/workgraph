# SPDX-License-Identifier: Apache-2.0
"""Forgiving readers for the study config: hub JSON and JSONL files, atomic
writes, and typed raw TOML values

Split out of :mod:`workgraph.agents.hub.study_config` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workgraph.state import write_json_atomic


def read_obj(path: Path) -> dict[str, Any]:
    """A hub JSON file as an object; ``{}`` when missing, unreadable, half
    written or not an object (a hand edit), so callers never crash on it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_rows(path: Path) -> list[dict[str, Any]]:
    """The object rows of a ``.jsonl`` log; bad or non-object lines skipped."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def write_json(path: Path, data: Any) -> None:
    """Write JSON atomically: a kill mid-write leaves the old file, never half."""
    write_json_atomic(path, data)


def _dict(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key) or {}
    if not isinstance(value, dict):
        raise ValueError(f"{key}: expected an object, got {type(value).__name__}")
    return value


def _list(value: Any, key: str) -> list[Any]:
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise ValueError(f"{key}: expected a list, got {type(value).__name__}")
    return value


def _int(raw: dict[str, Any], key: str, default: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool):
        raise ValueError(f"{key}: expected a whole number, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key}: expected a whole number, got {value!r}") from None
        if not number.is_integer():
            raise ValueError(f"{key}: expected a whole number, got {value!r}") from None
        return int(number)


def _bool(raw: dict[str, Any], key: str, default: bool) -> bool:
    """``"false"``/``"no"``/``"0"`` are false (``bool("false")`` is True)."""
    value = raw.get(key, default)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in ("true", "yes", "on", "1"):
            return True
        if word in ("false", "no", "off", "0", ""):
            return False
        raise ValueError(f"{key}: expected true or false, got {value!r}")
    return bool(value)
