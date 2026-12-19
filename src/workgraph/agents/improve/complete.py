# SPDX-License-Identifier: Apache-2.0
"""Is each feature's output for today whole? (ADR-0104)

A feature declares its check in the same ``feature.toml`` that holds its
quality metrics (ADR-0082)::

    feature = "agents.study"

    [[complete]]
    name = "study"                                   # the line in health status
    entry = "workgraph.agents.study.complete:today"  # fn(ctx) -> Verdict

An entry answers with a :class:`Verdict`: ``complete``, ``incomplete`` (why:
the exact gap) or ``skipped`` (why: not due, from a known list). A check that
raises is ``incomplete`` with the error, never a silent pass.
"""

from __future__ import annotations

import datetime as dt
import importlib
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import clock, report
from workgraph.agents.context import HubPaths
from workgraph.agents.improve import metrics

COMPLETE, INCOMPLETE, SKIPPED = "complete", "incomplete", "skipped"
STATES = (COMPLETE, INCOMPLETE, SKIPPED)


@dataclass(frozen=True)
class Verdict:
    name: str
    state: str  # one of STATES
    why: str = ""

    def line(self) -> str:
        return f"{self.name}: {self.state}" + (f" ({self.why})" if self.why else "")

    def to_json(self) -> dict[str, str]:
        return {"name": self.name, "state": self.state, "why": self.why}


def complete(name: str) -> Verdict:
    return Verdict(name, COMPLETE)


def incomplete(name: str, why: str) -> Verdict:
    return Verdict(name, INCOMPLETE, why)


def skipped(name: str, why: str) -> Verdict:
    return Verdict(name, SKIPPED, why)


@dataclass(frozen=True)
class Check:
    name: str
    feature: str
    entry: str
    source: Path


@dataclass
class Context:
    paths: HubPaths
    now: dt.datetime


def _checks_from(path: Path) -> list[Check]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from None
    feature = str(data.get("feature") or path.parent.name)
    out = []
    for raw in data.get("complete") or []:
        if not isinstance(raw, dict):
            continue
        name, entry = str(raw.get("name") or ""), str(raw.get("entry") or "")
        if not name or ":" not in entry:
            raise ValueError(f"{path}: each [[complete]] needs name and module:func")
        out.append(Check(name, feature, entry, path))
    return out


def discover(root: Path | None = None) -> list[Check]:
    """Every ``[[complete]]`` of every ``feature.toml`` under the package."""
    root = root or metrics.package_root()
    out: list[Check] = []
    for f in sorted(root.rglob(metrics.MANIFEST)):
        if "__pycache__" not in f.parts:
            out += _checks_from(f)
    return out


def evaluate(check: Check, ctx: Context) -> Verdict:
    module, _, name = check.entry.partition(":")
    try:
        fn: Callable[[Context], Any] = getattr(importlib.import_module(module), name)
        got = fn(ctx)
    except Exception as exc:  # a broken check is a finding, never a pass
        report.exception(
            "improve", f"complete check {check.name}", handled=report.Handled.ISOLATE
        )
        return incomplete(check.name, f"check raised {type(exc).__name__}: {exc}")
    if not isinstance(got, Verdict) or got.state not in STATES:
        return incomplete(check.name, f"check returned {got!r}, not a Verdict")
    return Verdict(check.name, got.state, got.why)


def run_all(
    paths: HubPaths, now: dt.datetime | None = None, root: Path | None = None
) -> list[Verdict]:
    ctx = Context(paths, now or clock.local())
    return [evaluate(c, ctx) for c in discover(root)]
