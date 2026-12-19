# SPDX-License-Identifier: Apache-2.0
"""``study site heal``: repair the website index from its last day of job runs
(``siteindex_heal``); the hourly `study-sites-alive` job runs it first."""

from __future__ import annotations

import argparse
from typing import Any

from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    h = sub.add_parser(
        "heal",
        help="Repair the site index from the last day of its job runs "
        "(killed runs, page families a server always fails)",
    )
    h.add_argument(
        "--show", action="store_true", help="print the last report, change nothing"
    )
    h.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_heal as heal

    if args.show:
        try:
            print((heal.folder(paths) / "heal.md").read_text(encoding="utf-8"), end="")
        except OSError:
            print("no heal report yet: workgraph agents study site heal")
            return 1
        return 0
    try:
        out = heal.run(paths)
    except Exception as exc:  # the hourly job's next step (alive) still runs
        _report.exception("study-sites", "run", exc)
        print(f"site heal stopped: {type(exc).__name__}: {exc}")
        return 0 if args.scheduled else 1
    print("\n".join(heal.lines(out)))
    return 0
