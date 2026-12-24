# SPDX-License-Identifier: Apache-2.0
"""``study mastery``: how well each concept is known (ADR-0093 §1).

Prints, per concept, p(known) from Bayesian Knowledge Tracing over every
graded attempt (``mastery.py``), the number of attempts and the last day one
was graded. ``cli.py`` registers :func:`add_parsers` and :data:`HANDLERS`.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.pack import mastery


def add_parsers(s: Any) -> None:
    m = s.add_parser(
        "mastery",
        help="How well you know each concept, from your graded answers (weakest first)",
    )
    m.add_argument(
        "--weakest",
        type=int,
        default=0,
        metavar="N",
        help="only the N least-known concepts (default: all)",
    )
    m.add_argument("--json", action="store_true", help="print JSON")


def _mastery(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    total = len(mastery.load(paths)["concepts"])
    rows = mastery.weakest(paths, args.weakest if args.weakest > 0 else total)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print(
            "no graded answers yet: run `workgraph agents study quiz`, "
            "`study today` or `study review` first"
        )
        return 0
    width = max(len(str(r.get("name") or r["concept"])) for r in rows)
    width = min(max(width, 7), 48)
    print(f"{'concept':<{width}}  p(known)  evidence  last seen")
    for r in rows:
        name = str(r.get("name") or r["concept"])[:width]
        print(
            f"{name:<{width}}  {float(r.get('p', 0)):>8.2f}  "
            f"{int(r.get('n', 0)):>8}  {r.get('last') or '-'}"
        )
    return 0


HANDLERS = {"mastery": _mastery}
