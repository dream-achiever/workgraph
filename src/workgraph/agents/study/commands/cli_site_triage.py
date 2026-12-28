# SPDX-License-Identifier: Apache-2.0
"""``study site triage [--apply | --undo DAY | --drop HOST WHY | --path-only
HOST ROOT | --keep-host HOST | --forget HOST] [--json]``: review every discovered
website (``siteindex.triage``) before it is read. Without ``--apply`` it is a
dry run: it writes ``siteindex/triage.md`` and changes nothing else.

``--all`` rechecks every site on the pages read (``siteindex.verdicts``) and
saves the verdicts; ``--all --apply --only HOST ...`` makes those of the named
hosts real, undone with ``--undo DAY`` like any apply."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    tr = sub.add_parser(
        "triage",
        help="Review discovered websites (keep / drop / keep path only) before "
        "they are read; a dry run unless --apply",
    )
    tr.add_argument("--apply", action="store_true", help="make the decisions real")
    tr.add_argument("--undo", default="", metavar="DAY", help="revert that day's apply")
    tr.add_argument(
        "--drop", nargs=2, metavar=("HOST", "WHY"), help="your decision: drop"
    )
    tr.add_argument(
        "--path-only",
        dest="path",
        nargs="+",
        metavar="HOST ROOT",
        help="your decision: keep only ROOT(s)",
    )
    tr.add_argument(
        "--keep-host", dest="keep", metavar="HOST", help="your decision: keep"
    )
    tr.add_argument("--forget", metavar="HOST", help="remove your decision")
    tr.add_argument(
        "--all",
        dest="every",
        action="store_true",
        help="recheck every site on the pages read; saves a verdict, reason, "
        "date and titles per site",
    )
    tr.add_argument(
        "--only", nargs="+", default=[], metavar="HOST",
        help="with --all --apply: the hosts to change, no others",
    )  # fmt: skip
    tr.add_argument("--json", action="store_true", help="the decisions as JSON")


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import triage

    if args.undo:
        got = triage.undo(paths, args.undo)
        print(f"undone {args.undo}: {len(got['skip'])} sites read again, "
              f"{len(got['paths'])} path cuts reverted")  # fmt: skip
        print("their old pages are in the Trash (workgraph-siteindex-<time>); move a "
              "folder back to ~/.agents/study/siteindex/ to keep it, "
              "or let it re-read")  # fmt: skip
        return 0
    if args.drop:
        triage.set_manual(paths, args.drop[0], "drop", args.drop[1])
    if args.path:
        if len(args.path) < 2:
            print("--path-only HOST ROOT [ROOT ...]")
            return 2
        triage.set_manual(paths, args.path[0], "path", "your choice", args.path[1:])
    if args.keep:
        triage.set_manual(paths, args.keep, "keep", "your choice")
    if args.forget:
        triage.set_manual(paths, args.forget, "")
    if args.every:
        return _every(args, paths)
    rows = triage.review_sites(paths)
    report = triage.write(paths, rows)
    if args.json:
        print(json.dumps(rows, indent=1))
    else:
        print(triage.render(rows).split("\n## ")[0])
        print(f"full list: {report}")
    if not args.apply:
        return 0
    got = triage.apply(paths, rows)
    print(f"applied: {len(got['skip'])} dropped (skip), {len(got['swept'])} never-kind "
          f"indexes swept, {len(got['paths'])} cut to their post section, "
          f"{got['dropped_pages']} indexed pages moved to the Trash")  # fmt: skip
    print("undo: workgraph agents study site triage --undo "
          f"{clock.local():%Y-%m-%d}")  # fmt: skip
    return 0


def _every(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.study.siteindex import triage, verdicts

    if args.apply and not args.only:
        print("name the hosts to change: --all --apply --only HOST ...")
        return 2
    rows = verdicts.build(paths)
    saved = verdicts.write(paths, rows)
    print(json.dumps(rows, indent=1) if args.json else verdicts.render(rows))
    if not args.json:
        print(f"every verdict: {saved}")
    if not args.apply:
        return 0
    mine = [r for r in verdicts.named(rows, args.only) if r["decision"] != "keep"]
    got = triage.apply(paths, mine, sweep=False)
    left = {h.lower().removeprefix("www.") for h in args.only}
    left -= {r["host"] for r in mine}
    if left:
        print("unchanged (verdict keep, or unknown): " + ", ".join(sorted(left)))
    print(f"applied: {len(got['skip'])} removed, {len(got['paths'])} cut to a "
          f"section, {got['dropped_pages']} indexed pages moved to the Trash; undo: "
          "workgraph agents study site triage --undo "
          f"{clock.local():%Y-%m-%d}")  # fmt: skip
    return 0
