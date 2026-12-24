# SPDX-License-Identifier: Apache-2.0
"""``study heal``: what the daily run repaired by itself, and today's state."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.pack import heal


def add_parsers(s: Any) -> None:
    h = s.add_parser("heal", help="What the daily run repaired by itself")
    h.add_argument("--json", action="store_true")
    h.add_argument("--limit", type=int, default=20)


def _heal(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    day = cfg.study_day(clock.local())
    fix = heal.plan(paths, day)
    repairs = heal.journal(paths, max(1, args.limit))
    data: dict[str, Any] = {
        "day": day.isoformat(),
        "lean_today": fix.lean,
        "restart_concepts": sorted(fix.restart),
        "retry_after_min": int(heal.retry_after(paths, day).total_seconds() // 60),
        "repairs": repairs,
    }
    if args.json:
        print(json.dumps(data, indent=1))
        return 0
    print(
        f"today {data['day']}: "
        + ("lean pack" if fix.lean else "normal pack")
        + (
            f"; writing again from scratch: {', '.join(data['restart_concepts'])}"
            if fix.restart
            else ""
        )
        + f"; a failed run is retried after {data['retry_after_min']} min"
    )
    for row in repairs:
        print(
            f"{row.get('at', '?')}  {row.get('kind', '?'):14} {row.get('detail', '')}"
        )
    if not repairs:
        print("no repairs needed so far")
    return 0


HANDLERS = {"heal": _heal}
