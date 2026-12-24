# SPDX-License-Identifier: Apache-2.0
"""``study site review``: which bookmarked websites do not help with software
or AI engineering, interview prep, CS or engineering blogs (ADR-0077 §39)."""

from __future__ import annotations

import argparse
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    rv = sub.add_parser(
        "review",
        help="Websites that do not help with software/AI engineering, interview"
        " prep, CS or engineering blogs (review-not-helpful.txt)",
    )
    rv.add_argument(
        "--model",
        type=int,
        default=-1,
        metavar="N",
        help="let local models judge N more websites the rules cannot decide"
        " (0 = all); runs on this Mac only",
    )
    rv.add_argument(
        "--auto",
        choices=("on", "off"),
        default="",
        help="on: remove flagged websites automatically on every list refresh",
    )


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import list as siteindex_list
    from workgraph.agents.study.siteindex import review

    if args.auto:
        cfg.site_review_remove = args.auto == "on"
        cfgmod.save(paths, cfg)
        print(f"remove automatically: {args.auto}")
    if args.model >= 0:
        done, why = review.judge(paths, limit=args.model)
        print(f"local models judged {done} websites" + (f" ({why})" if why else ""))
    siteindex_list.write(paths)
    p = review.path_of(paths)
    heads = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln[:3] == "## "]
    print(f"{p}")
    for h in heads:
        print("  " + h[3:])
    if not heads:
        print("  nothing flagged")
    return 0
