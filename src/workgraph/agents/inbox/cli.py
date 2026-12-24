# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents inbox``: every queue that waits for you, in one list (ADR-0109).

    workgraph agents inbox [--source NAME] [--older DAYS] [--limit N] [--json] [--fast]
    workgraph agents inbox archive                 # what the archive policy moved out
    workgraph agents inbox restore KEY... | --all  # bring archived items back
    workgraph agents inbox config [--archive-after DAYS|off]
                                  [--session inbox|lines|full]
    workgraph agents inbox digest                  # write the weekly digest now

Read-only over the queues: no queue's store is changed. Each queue keeps its
own command (``todo list``, ``lessons review``, ``learn check`` ...).
"""

from __future__ import annotations

import argparse
import json
import time
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.inbox import store
from workgraph.agents.inbox.build import (
    build,
    render_digest,
    render_table,
)
from workgraph.agents.inbox.model import select
from workgraph.agents.inbox.sources import NAMES

HELP = "Everything that waits for you, in one prioritised list (read-only)"


def _sources(values: list[str] | None) -> list[str]:
    out = [v.strip() for raw in values or [] for v in raw.split(",") if v.strip()]
    bad = [v for v in out if v not in NAMES]
    if bad:
        raise ValueError(f"unknown source {', '.join(bad)}; one of: {', '.join(NAMES)}")
    return out


def add_inbox_parser(asub: Any) -> None:
    p = asub.add_parser("inbox", help=HELP)
    p.add_argument(
        "--source",
        action="append",
        metavar="NAME",
        help=f"Only these queues (repeat or comma-separate): {', '.join(NAMES)}",
    )
    p.add_argument(
        "--older", type=float, metavar="DAYS", help="Only items this old or older"
    )
    p.add_argument("--limit", type=int, default=25, help="Rows to show (0 = all)")
    p.add_argument("--json", action="store_true", help="Print JSON")
    p.add_argument(
        "--fast",
        action="store_true",
        help="Doctor and health from the last full run (as the session hook)",
    )
    sub = p.add_subparsers(dest="inbox_command")
    sub.add_parser("archive", help="Items the archive policy moved out of the inbox")
    r = sub.add_parser("restore", help="Bring archived items back into the inbox")
    r.add_argument("keys", nargs="*", help="Item keys (from `inbox archive`)")
    r.add_argument("--all", action="store_true", help="Restore every archived item")
    c = sub.add_parser("config", help="Archive age and session-start output")
    c.add_argument(
        "--archive-after",
        metavar="DAYS|off",
        help="Archive items this many days old (off = never, the default)",
    )
    c.add_argument(
        "--session",
        choices=store.SESSION_MODES,
        help="Session start: one inbox line, or the old per-queue lines",
    )
    sub.add_parser("digest", help="Write ~/.agents/pending/inbox-weekly.md now")


def _now_stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _cmd_config(args: argparse.Namespace, paths: HubPaths) -> int:
    cfg = store.load_config(paths)
    changed = False
    if args.archive_after is not None:
        value = str(args.archive_after).strip().lower()
        cfg.archive_after_days = 0 if value in ("off", "0", "") else int(value)
        changed = True
    if args.session:
        cfg.session = args.session
        changed = True
    if changed:
        store.save_config(paths, cfg)
    after = f"{cfg.archive_after_days} days" if cfg.archive_after_days else "off"
    print(
        f"archive after: {after}\nsession start: {cfg.session}\n"
        f"file: {paths.display(store.config_path(paths))}"
    )
    return 0


def _cmd_archive(args: argparse.Namespace, paths: HubPaths) -> int:
    rows = store.load_archive(paths)
    live = {k: r for k, r in rows.items() if not r.get("restored_at")}
    if args.json:
        print(json.dumps(live, indent=2))
        return 0
    if not live:
        print("nothing archived")
        return 0
    for key, row in sorted(live.items(), key=lambda kv: kv[1].get("archived_at", "")):
        item = row.get("item", {})
        print(
            f"{key}  archived {row.get('archived_at')} ({row.get('why', '')}): "
            f"{str(item.get('title', ''))[:100]}"
        )
    print(
        f"\n{len(live)} archived; bring back: "
        "workgraph agents inbox restore KEY (or --all)"
    )
    return 0


def _cmd_restore(args: argparse.Namespace, paths: HubPaths) -> int:
    if not args.keys and not args.all:
        raise ValueError("give item keys or --all")
    done = store.restore(paths, list(args.keys), _now_stamp(), every=args.all)
    print(f"restored {len(done)}: {', '.join(done) or 'nothing'}")
    return 0


def cmd_inbox(args: argparse.Namespace, paths: HubPaths) -> int:
    try:
        action = getattr(args, "inbox_command", None)
        if action == "config":
            return _cmd_config(args, paths)
        if action == "archive":
            return _cmd_archive(args, paths)
        if action == "restore":
            return _cmd_restore(args, paths)
        names = _sources(args.source)
        box = build(paths, fast=args.fast, names=names)
        if action == "digest" or (
            not names and not args.fast and store.digest_due(paths, time.time())
        ):
            path = store.write_digest(paths, render_digest(box))
            box.notes.append(f"Weekly digest: {paths.display(path)}")
        items = select(box.items, sources=names, older=args.older)
        if args.json:
            data = box.to_json()
            data["items"] = [i.to_json() for i in items]
            data["count"] = len(items)
            print(json.dumps(data, indent=2))
        else:
            print(render_table(box, items, args.limit))
    except ValueError as exc:
        print(f"inbox: {exc}")
        return 2
    return 0
