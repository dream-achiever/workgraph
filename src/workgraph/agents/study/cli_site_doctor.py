# SPDX-License-Identifier: Apache-2.0
"""``study site doctor``: run the daily site doctor now (``siteindex_doctor``)
and print its report; ``--undo DAY`` puts a day's removed pages back."""

from __future__ import annotations

import argparse
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    d = sub.add_parser(
        "doctor",
        help="Daily site doctor now: failures that do not heal, junk and "
        "off-goal pages out of search, report",
    )
    d.add_argument(
        "--undo",
        default="",
        metavar="DAY",
        help="put back the pages removed on DAY (YYYY-MM-DD, or 'all')",
    )
    d.add_argument("--host", default="", help="with --undo: only hosts containing this")
    d.add_argument(
        "--show", action="store_true", help="print the last report, change nothing"
    )


def _deadline() -> float | None:
    """``time.monotonic()`` by which a scheduled doctor stops (its progress is
    saved; the next run goes on); None when typed by hand (no limit). Before,
    a goal change made the doctor score all sites again in one go and the
    job killed it at 900 s (study-sites-status, 2026-12-17 07:11 and 08:14)."""
    import time

    from workgraph.agents.schedule import deadline
    from workgraph.agents.study.siteindex_run import STOP_MARGIN

    left = deadline.seconds_left()
    if left is None:
        return None
    return time.monotonic() + max(0.0, left - STOP_MARGIN)


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_doctor as doctor

    if args.undo:
        n = doctor.undo(paths, args.undo.strip(), (args.host or "").strip().lower())
        print(f"{n} pages back in search; the doctor keeps them from now on")
        return 0
    latest = doctor.folder(paths) / "latest.md"
    if not args.show:
        doctor.run(paths, cfg, log=print, force=True, deadline=_deadline())
    try:
        print(latest.read_text(encoding="utf-8"), end="")
    except OSError:
        print("no doctor report yet: workgraph agents study site doctor")
        return 1
    return 0
