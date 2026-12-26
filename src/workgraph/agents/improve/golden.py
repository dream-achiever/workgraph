# SPDX-License-Identifier: Apache-2.0
"""Is each golden set balanced? (ADR-0113)

A golden set can only judge what it holds: a use case with one case has no
rate, and one with most of the cases decides the whole score. This counts the
cases per use case in every ``golden.toml`` of the package, in the files the
metrics declare, and in the developer's own ``~/.agents/study/golden.toml``.

The use case of a case is its ``use_case``, ``topic`` or ``kind`` field, else
what the case tests: a planted error, an omission, or a clean answer.
"""

from __future__ import annotations

import tomllib
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub import metrics

MIN_CASES = 5  # per use case: fewer give no stable rate
MAX_SHARE = 0.6  # one use case above this decides the overall score
FIELDS = ("use_case", "topic", "kind")


@dataclass
class Balance:
    file: str
    total: int
    counts: dict[str, int]
    problems: list[str]

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def use_case(case: dict[str, Any]) -> str:
    for f in FIELDS:
        if case.get(f):
            return str(case[f])
    if case.get("missing"):
        return "omission"
    return "planted error" if case.get("errors") else "clean"


def balance(path: Path) -> Balance:
    """One file's counts; an unreadable or empty file is itself a problem."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8")).get("case")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return Balance(str(path), 0, {}, [f"not readable: {exc}"])
    cases = [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []
    if not cases:
        return Balance(str(path), 0, {}, ["no cases"])
    counts = Counter(use_case(c) for c in cases)
    total = len(cases)
    problems = [
        f"{name}: {n} case(s), below {MIN_CASES}"
        for name, n in sorted(counts.items())
        if n < MIN_CASES
    ]
    if len(counts) > 1:
        problems += [
            f"{name}: {n / total:.0%} of the set, above {MAX_SHARE:.0%}"
            for name, n in sorted(counts.items())
            if n / total > MAX_SHARE
        ]
    return Balance(str(path), total, dict(sorted(counts.items())), problems)


def files(paths: HubPaths, root: Path | None = None) -> list[Path]:
    root = root or metrics.package_root()
    found = set(root.rglob("golden.toml"))
    found |= {s.golden for s in metrics.discover(paths, root) if s.golden}
    mine = paths.agents_dir / "study" / "golden.toml"
    if mine.is_file():
        found.add(mine)
    return sorted(found)


def report(paths: HubPaths, root: Path | None = None) -> list[Balance]:
    return [balance(f) for f in files(paths, root)]
