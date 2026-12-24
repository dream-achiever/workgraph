# SPDX-License-Identifier: Apache-2.0
"""``study lockwatch``: post the day's cards when the screen locks (no polling).

- ``study lockwatch``: listen (what the LaunchAgent runs);
- ``--install`` / ``--uninstall``: its LaunchAgent (``lockwatch.LABEL``).
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.pack import lockscreen, lockwatch


def add_parsers(s: Any) -> None:
    w = s.add_parser(
        "lockwatch",
        help="Post the day's cards the moment the screen locks (event, no polling)",
    )
    g = w.add_mutually_exclusive_group()
    g.add_argument("--install", action="store_true", help="start it at every login")
    g.add_argument("--uninstall", action="store_true", help="stop and remove it")


def _log(msg: str) -> None:
    print(f"[{clock.local():%H:%M:%S}] {msg}", flush=True)


def on_lock(paths: HubPaths) -> None:
    """One screen lock: the same rules as ``study lockscreen``."""
    from workgraph.agents.study import notifier

    cfg = cfgmod.load(paths)  # read per lock: config changes apply at once
    msg = lockscreen.step(paths, cfg, clock.local())
    notifier.flush_held(paths)
    _log(msg or "locked: nothing to post (no pack, quiet hours, paused or done)")


def _lockwatch(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    if args.install:
        dest = lockwatch.install(paths)
        print(f"installed {lockwatch.LABEL}: {dest}")
        if not lockscreen.enabled(cfg):
            print(
                "note: cards as lock-screen notifications are off; turn them on: "
                "workgraph agents study config --lock-notify on"
            )
        return 0
    if args.uninstall:
        removed = lockwatch.uninstall(paths)
        print(f"{'removed' if removed else 'not installed'}: {lockwatch.LABEL}")
        return 0
    if sys.platform != "darwin":
        print("study lockwatch needs macOS", file=sys.stderr)
        return 1
    _log("listening for screen locks")
    lockwatch.listen(lambda: on_lock(paths))
    return 0


HANDLERS = {"lockwatch": _lockwatch}
