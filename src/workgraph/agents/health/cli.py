# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents health``: run, fixes, undo."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.context import HubPaths


def add_health_parser(asub: Any) -> None:
    p = asub.add_parser(
        "health",
        help="Did each daily feature really produce its result? 14-day grid, "
        "named causes, bounded automatic fixes (no models)",
    )
    sub = p.add_subparsers(dest="health_command", required=True)
    run = sub.add_parser(
        "run", help="Check, fix tier B, write ~/.agents/pending/health.md"
    )
    run.add_argument("--days", type=int, default=14)
    run.add_argument(
        "--no-fix", action="store_true", help="report only; change nothing"
    )
    run.add_argument("--no-notify", action="store_true")
    run.add_argument(
        "--scheduled", action="store_true", help="as the scheduled job runs it"
    )
    run.add_argument("--json", action="store_true")
    fx = sub.add_parser("fixes", help="Automatic fixes and their undo commands")
    fx.add_argument("--json", action="store_true")
    un = sub.add_parser("undo", help="Undo one automatic fix")
    un.add_argument("id")


def cmd_health(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.health import fixes

    if args.health_command == "undo":
        print(fixes.undo(paths, args.id))
        return 0
    if args.health_command == "fixes":
        rows = fixes.load(paths)
        if args.json:
            print(json.dumps(fixes.as_json(rows), indent=2))
        else:
            for f in rows or []:
                print(f"{f.id}  {f.line()}")
            if not rows:
                print("no automatic fixes yet")
        return 0
    from workgraph.agents.health import run as run_mod

    res = run_mod.run(
        paths,
        days=max(1, args.days),
        fix=not args.no_fix,
        notify=not args.no_notify,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "path": str(res.path),
                    "failed": [
                        {"day": str(c.day), "feature": c.feature, "why": c.why}
                        for c in res.cells
                        if c.status == "fail"
                    ],
                    "causes": [
                        {
                            "day": str(c.day),
                            "job": c.job,
                            "name": c.name,
                            "evidence": c.evidence,
                        }
                        for c in res.causes
                    ],
                    "fixes": fixes.as_json(res.fixes),
                    "needs_you": res.needs_you,
                    "told": res.told,
                },
                indent=2,
            )
        )
    else:
        fails = sum(1 for c in res.cells if c.status == "fail")
        print(
            f"health: {fails} failed day(s), {len(res.causes)} cause(s), "
            f"{len(res.fixes)} fix(es), {len(res.needs_you)} need you -> {res.path}"
        )
    return 0
