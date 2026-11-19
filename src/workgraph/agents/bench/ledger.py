# SPDX-License-Identifier: Apache-2.0
"""The bench ledger: one JSON line per run, best valid run, compare (ADR-0075)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths


def ledger_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "bench" / "ledger.jsonl"


def append(paths: HubPaths, run: dict[str, Any]) -> None:
    path = ledger_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(run, sort_keys=True) + "\n")


def runs(paths: HubPaths, suite: str | None = None) -> list[dict[str, Any]]:
    try:
        lines = ledger_path(paths).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rec, dict) and (suite is None or rec.get("suite") == suite):
            out.append(rec)
    return out


def best_valid(
    history: list[dict[str, Any]], cases_hash: str, exclude: str = ""
) -> dict[str, Any] | None:
    """The highest-scoring valid run on the same cases (earliest wins a tie)."""
    pool = [
        r
        for r in history
        if r.get("valid") is True
        and r.get("cases_hash") == cases_hash
        and r.get("id") != exclude
    ]
    return max(
        pool, key=lambda r: (float(r.get("total", 0)), -history.index(r)), default=None
    )


@dataclass
class Comparison:
    run: dict[str, Any]
    best: dict[str, Any] | None
    accepted: bool
    reason: str
    per_case: dict[str, float]

    @property
    def delta(self) -> float | None:
        if self.best is None:
            return None
        return round(float(self.run["total"]) - float(self.best["total"]), 4)

    def to_json(self) -> dict[str, Any]:
        return {
            "run": self.run.get("id"),
            "best": self.best.get("id") if self.best else None,
            "accepted": self.accepted,
            "reason": self.reason,
            "delta": self.delta,
            "per_case": self.per_case,
        }


def compare(history: list[dict[str, Any]], run_id: str = "") -> Comparison:
    if not history:
        raise ValueError("no runs for this suite")
    run = (
        next((r for r in history if r.get("id") == run_id), None)
        if run_id
        else history[-1]
    )
    if run is None:
        raise ValueError(f"no run {run_id!r}")
    earlier = history[: history.index(run)]
    best = best_valid(earlier, str(run.get("cases_hash")))
    scores = run.get("scores") or {}
    base = (best or {}).get("scores") or {}
    per_case = {
        c: round(float(s) - float(base.get(c, 0)), 4) for c, s in scores.items()
    }
    if run.get("valid") is not True:
        unproven = [k for k, v in (run.get("preconditions") or {}).items() if not v]
        return Comparison(
            run,
            best,
            False,
            f"run is invalid (not proven: {', '.join(unproven) or '?'})",
            per_case,
        )
    if best is None:
        return Comparison(run, None, True, "first valid run on these cases", per_case)
    if float(run["total"]) < float(best["total"]):
        return Comparison(run, best, False, "worse than the best valid run", per_case)
    return Comparison(run, best, True, "not worse than the best valid run", per_case)


def best_by_model(history: list[dict[str, Any]]) -> list[tuple[str, float, str]]:
    """``(model, best valid total, run id)`` per model, best first, on the
    newest cases hash of the suite."""
    valid = [r for r in history if r.get("valid") is True]
    if not valid:
        return []
    current = valid[-1].get("cases_hash")
    best: dict[str, dict[str, Any]] = {}
    for r in valid:
        if r.get("cases_hash") != current:
            continue
        model = str(r.get("model"))
        if model not in best or float(r["total"]) > float(best[model]["total"]):
            best[model] = r
    rows = [(m, float(r["total"]), str(r["id"])) for m, r in best.items()]
    return sorted(rows, key=lambda row: (-row[1], row[0]))
