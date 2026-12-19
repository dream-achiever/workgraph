# SPDX-License-Identifier: Apache-2.0
"""``study site watch``: the site index by hour, day, week, month and year
(``siteindex_watch``). The hourly ``health watch`` job runs it; by hand it
prints the latest reports, one period, or runs a tick now."""

from __future__ import annotations

import argparse
import datetime as dt
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    w = sub.add_parser(
        "watch",
        help="Site index log, audit and alerts by hour, day, week, month, year",
    )
    w.add_argument(
        "--period",
        default="",
        choices=["", "hour", "day", "week", "month", "year"],
        help="print one period's report (the current one, so far, by default)",
    )
    w.add_argument("key", nargs="?", default="", help="with --period: which one")
    w.add_argument(
        "--run",
        action="store_true",
        help="log, audit and fix the periods closed since the last tick now",
    )
    w.add_argument(
        "--no-fix", action="store_true", help="with --run: no heal, no todos"
    )


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.health import periods as P
    from workgraph.agents.study import siteindex_watch as watch

    if args.run:
        res = watch.tick(paths, fix=not args.no_fix)
        built = (
            ", ".join(f"{len(v)} {k}" for k, v in res.built.items()) or "nothing new"
        )
        print(
            f"site watch: {built}; {len(res.fixes)} fix line(s), "
            f"{len(res.todos)} new todo(s)"
        )
        for line in [*res.alerts, *res.fixes]:
            print(f"  {line}")
        return 0
    if not args.period:
        try:
            print(watch.index_file(paths).read_text(encoding="utf-8"), end="")
        except OSError:
            print("no site watch yet: workgraph agents study site watch --run")
            return 1
        return 0
    now = clock.local()
    key = args.key or P.key_of(args.period, now)
    try:
        start = P.bounds(args.period, key)[0]
    except ValueError as exc:
        print(exc)
        return 2
    prev = P.bounds(args.period, P.prev_key(args.period, key))[0]
    since = (min(start, prev) - dt.timedelta(days=watch.NEW_KIND_DAYS + 1)).date()
    ev = watch.Evidence.read(paths, since, now)
    _s, _found, text = watch.report(paths, args.period, key, ev, write=False)
    print(text, end="")
    return 0
