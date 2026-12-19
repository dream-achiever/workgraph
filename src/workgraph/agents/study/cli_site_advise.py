# SPDX-License-Identifier: Apache-2.0
"""``study site advise``: should you sign in to a website, for your goal?
(``siteindex_signin_advice``)."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    ad = sub.add_parser(
        "advise",
        help="Should you sign in to a website for your goal? Any site, or the "
        "daily advice for the sign-in queue and the sites you are signed in to",
    )
    ad.add_argument(
        "hosts",
        nargs="*",
        metavar="HOST",
        help="sites to judge now (abbyy.com or a full address); none: the report",
    )
    ad.add_argument(
        "--now",
        action="store_true",
        help="run the daily pass now (sign-in queue and signed-in sites due)",
    )
    ad.add_argument("--json", action="store_true")


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_signin_advice as advice

    today = clock.today()
    if args.hosts:
        adv = advice.Advisor(paths)
        data = advice.load(paths)
        rows = []
        for h in args.hosts:
            row = adv.advise(h) | {"day": today.isoformat(), "asked": True}
            old = data["hosts"].get(row["host"]) or {}
            row |= {k: old[k] for k in ("queue", "signed", "removed") if k in old}
            if row["host"]:
                data["hosts"][row["host"]] = row
            rows.append(row)
        data.setdefault("day", today.isoformat())
        advice.save(paths, data)
        if args.json:
            print(json.dumps(rows, indent=1))
            return 0
        for r in rows:
            print(f"{r['host'] or '?'}: {advice.answer(r)}")
            cmd = advice.command(r)
            if cmd:
                print(f"  next: {cmd}")
        return 0
    if args.now:
        got = advice.daily(paths, cfg, today, print)
        if not got["judged"]:
            print("sign-in advice: nothing due (every site judged within its time)")
    data = advice.load(paths)
    if args.json:
        print(json.dumps(data, indent=1))
        return 0
    if not data["hosts"]:
        print(
            "no sign-in advice yet: the study-sites job writes it, or run "
            "`workgraph agents study site advise --now`"
        )
        return 0
    print(advice.report(data), end="")
    print(f"(saved: {advice.path_of(paths).with_name(advice.REPORT)})")
    return 0
