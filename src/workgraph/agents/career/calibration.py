# SPDX-License-Identifier: Apache-2.0
"""``career calibration``: how well your "I feel ready" matched the outcome.

Each debrief can store ``predicted`` (1-5, how ready you felt before the
round) and, later, ``outcome``. Rounds with both (pass/offer = passed,
fail = not passed; pending and withdrawn are skipped) give:

- per predicted level 1-5: rounds and the share passed;
- a Brier score: mean of (p - o)^2 with p = 0.1/0.3/0.5/0.7/0.9 for levels
  1..5 and o = 1 passed, 0 not (0 is perfect, 0.25 is always guessing 50%);
- the mean gap p - o: above +0.1 overconfident, below -0.1 underconfident,
  else calibrated; fewer than ``MIN_ROUNDS`` rounds give no verdict.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.career import debrief
from workgraph.agents.context import HubPaths

PROB = {1: 0.1, 2: 0.3, 3: 0.5, 4: 0.7, 5: 0.9}
PASSED = ("pass", "offer")
FAILED = ("fail",)
MIN_ROUNDS = 5
TOLERANCE = 0.1


def _rows(paths: HubPaths) -> list[tuple[int, int]]:
    """``(predicted 1-5, passed 0/1)`` for every round with both."""
    out: list[tuple[int, int]] = []
    for r in debrief.debriefs(paths):
        outcome = r.get("outcome")
        if outcome not in PASSED + FAILED:
            continue
        try:
            level = int(r.get("predicted") or 0)
        except (TypeError, ValueError):
            continue
        if level in PROB:
            out.append((level, int(outcome in PASSED)))
    return out


def report(paths: HubPaths) -> dict[str, Any]:
    rows = _rows(paths)
    levels = []
    for level in sorted(PROB):
        hits = [o for lv, o in rows if lv == level]
        levels.append(
            {
                "predicted": level,
                "expected": PROB[level],
                "rounds": len(hits),
                "passed": sum(hits),
                "passed_share": round(sum(hits) / len(hits), 2) if hits else None,
            }
        )
    n = len(rows)
    brier = round(sum((PROB[lv] - o) ** 2 for lv, o in rows) / n, 3) if n else None
    gap = round(sum(PROB[lv] - o for lv, o in rows) / n, 3) if n else None
    if n < MIN_ROUNDS or gap is None:
        verdict = f"not enough rounds (need {MIN_ROUNDS})"
    elif gap > TOLERANCE:
        verdict = "overconfident"
    elif gap < -TOLERANCE:
        verdict = "underconfident"
    else:
        verdict = "calibrated"
    return {
        "rounds": n,
        "levels": levels,
        "brier": brier,
        "gap": gap,
        "verdict": verdict,
    }


def render(rep: dict[str, Any]) -> str:
    out = [
        "Calibration: how ready you felt (1-5) vs the outcome",
        "",
        "felt  expected  rounds  passed",
    ]
    for row in rep["levels"]:
        share = (
            "-"
            if row["passed_share"] is None
            else f"{round(100 * row['passed_share'])}%"
        )
        out.append(
            f"{row['predicted']:>4}  {round(100 * row['expected']):>7}%  "
            f"{row['rounds']:>6}  {share:>6}"
        )
    out.append("")
    if rep["rounds"]:
        out.append(
            f"Brier score {rep['brier']} over {rep['rounds']} rounds (0 perfect, "
            f"0.25 = always 50%); mean gap felt - result {rep['gap']:+}"
        )
    else:
        out.append(
            "No rounds with both a prediction and an outcome yet: record "
            "`career debrief ... --predicted N`, then `career outcome`."
        )
    out.append(f"Verdict: {rep['verdict']}")
    return "\n".join(out)


def cmd(args: argparse.Namespace, paths: HubPaths, cfg: Any = None) -> int:
    rep = report(paths)
    if getattr(args, "json", False):
        print(json.dumps(rep, indent=2))
    else:
        print(render(rep))
    return 0


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "calibration",
        help="How well your predicted readiness (debrief --predicted) matched "
        "the outcomes",
    )
    p.add_argument("--json", action="store_true", help="print the numbers as JSON")
