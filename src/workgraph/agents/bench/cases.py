# SPDX-License-Identifier: Apache-2.0
"""Bench cases and scoring (ADR-0075)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

SUFFIXES = (".json", ".yaml", ".yml")


@dataclass(frozen=True)
class Case:
    id: str
    input: Any
    expected: dict[str, Any]

    @property
    def text(self) -> str:
        return (
            self.input
            if isinstance(self.input, str)
            else json.dumps(self.input, indent=2)
        )


def load_cases(folder: Path) -> list[Case]:
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder")
    out: list[Case] = []
    seen: set[str] = set()
    for path in sorted(p for p in folder.iterdir() if p.suffix in SUFFIXES):
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw) if path.suffix == ".json" else yaml.safe_load(raw)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{path.name}: a case is a mapping")
        cid = str(data.get("id") or path.stem)
        expected = data.get("expected")
        if "input" not in data or not isinstance(expected, dict) or not expected:
            raise ValueError(
                f"{path.name}: needs input and a non-empty expected mapping"
            )
        if cid in seen:
            raise ValueError(f"{path.name}: duplicate case id {cid!r}")
        seen.add(cid)
        out.append(Case(cid, data["input"], expected))
    if not out:
        raise ValueError(f"no cases (*.json, *.yaml) in {folder}")
    return out


def cases_hash(cases: list[Case]) -> str:
    blob = json.dumps(
        [{"id": c.id, "input": c.input, "expected": c.expected} for c in cases],
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def first_object(text: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _norm(value: Any) -> Any:
    return value.strip().lower() if isinstance(value, str) else value


def matches(matcher: Any, value: Any) -> bool:
    if (
        isinstance(matcher, dict)
        and len(matcher) >= 1
        and set(matcher) <= {"contains", "regex", "one_of", "min", "max"}
    ):
        if "contains" in matcher:
            return str(matcher["contains"]).lower() in str(value or "").lower()
        if "regex" in matcher:
            return re.search(str(matcher["regex"]), str(value or "")) is not None
        if "one_of" in matcher:
            return _norm(value) in [_norm(v) for v in matcher["one_of"] or []]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        return bool(matcher.get("min", value) <= value <= matcher.get("max", value))
    if isinstance(matcher, list) and isinstance(value, list):
        return {json.dumps(_norm(v)) for v in matcher} == {
            json.dumps(_norm(v)) for v in value
        }
    return bool(_norm(matcher) == _norm(value))


def score(case: Case, answer: str) -> tuple[float, list[str]]:
    """``(share of expected fields matched, names of the fields that missed)``."""
    obj = first_object(answer) or {}
    missed = [
        f for f, m in case.expected.items() if f not in obj or not matches(m, obj[f])
    ]
    return round(1 - len(missed) / len(case.expected), 4), missed
