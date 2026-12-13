# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents brief run|status|repo|slot|schedule``."""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.brief import config as cfg
from workgraph.agents.brief import runner, schedule, slots
from workgraph.agents.context import HubPaths


def add_brief_parser(asub: Any) -> None:
    p = asub.add_parser(
        "brief",
        help="Pending work in chosen repos/branches, every morning and Friday night",
    )
    bsub = p.add_subparsers(dest="brief_command")
    run = bsub.add_parser("run", help="Write ~/.agents/pending/brief.md now")
    run.add_argument(
        "--scheduled",
        action="store_true",
        help="LaunchAgent mode: only when a slot is due and the user is present",
    )
    run.add_argument("--no-model", action="store_true", help="facts only, no summary")
    run.add_argument("--json", action="store_true")
    run.add_argument("--print", action="store_true", help="print the brief too")
    st = bsub.add_parser("status", help="Repos, slots, last run and schedule state")
    st.add_argument("--json", action="store_true")

    repo = bsub.add_parser("repo", help="Repos the brief covers")
    rsub = repo.add_subparsers(dest="repo_command", required=True)
    add = rsub.add_parser("add", help="Add or replace a repo")
    add.add_argument("path")
    add.add_argument("--branch", help="only this branch (work items and git facts)")
    add.add_argument("--project", help="work-log project name, if not the repo name")
    rm = rsub.add_parser("remove")
    rm.add_argument("path")
    rsub.add_parser("list")

    slot = bsub.add_parser("slot", help="When the brief is delivered")
    ssub = slot.add_subparsers(dest="slot_command", required=True)
    sset = ssub.add_parser("set", help="Add or replace a time window")
    sset.add_argument("name")
    sset.add_argument(
        "--days", default="daily", help="daily, weekdays, mon-fri, fri, ..."
    )
    sset.add_argument("--from", dest="start", required=True, help="HH:MM")
    sset.add_argument("--to", dest="end", required=True, help="HH:MM (same day)")
    srm = ssub.add_parser("remove")
    srm.add_argument("name")
    ssub.add_parser("list")

    sch = bsub.add_parser(
        "schedule", help="LaunchAgent: every 30 min, after wake and at login (macOS)"
    )
    sch.add_argument("action", choices=["install", "uninstall", "status", "print"])


def cmd_brief(args: argparse.Namespace, paths: HubPaths) -> int:
    command = getattr(args, "brief_command", None) or "run"
    if command == "run":
        return _cmd_run(args, paths)
    if command == "status":
        return _cmd_status(args, paths)
    if command == "repo":
        return _cmd_repo(args, paths)
    if command == "slot":
        return _cmd_slot(args, paths)
    return _cmd_schedule(args, paths)


def _cmd_run(args: argparse.Namespace, paths: HubPaths) -> int:
    if getattr(args, "scheduled", False):
        from workgraph.agents.localmodels.hours import mark_background

        mark_background()  # model work obeys the model hours (ADR-0087)
        result = runner.run_scheduled(
            paths, use_model=not getattr(args, "no_model", False)
        )
    else:
        result = runner.run_now(paths, use_model=not getattr(args, "no_model", False))
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if getattr(args, "json", False):
        print(json.dumps(dataclasses.asdict(result), indent=2))
    elif result.status == "skipped":
        print(f"{stamp} brief skipped: {result.reason}")
    else:
        total = sum(result.counts.values())
        print(
            f"{stamp} brief written: {result.path} ({total} item(s); "
            f"summary: {result.summary})"
        )
        if getattr(args, "print", False):
            print(Path(result.path).read_text(encoding="utf-8"))
    return 0


def _cmd_status(args: argparse.Namespace, paths: HubPaths) -> int:
    config = cfg.load_config(paths)
    state = slots.load_state(paths)
    now = dt.datetime.now()
    nxt = slots.next_slot(config, now)
    data: dict[str, Any] = {
        "config": config.to_json(paths),
        "due_now": slots.due_slots(config, state, now),
        "next_slot": (
            {"name": nxt[0], "at": nxt[1].isoformat(timespec="minutes")}
            if nxt
            else None
        ),
        "state": state,
        "schedule": schedule.status(paths),
        "output": paths.display(runner.output_path(paths)),
    }
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print(f"config: {paths.display(cfg.config_path(paths))}")
    for repo in config.repos:
        scope = f"branch {repo.branch}" if repo.branch else "checked-out branch"
        print(f"  repo {paths.display(repo.path)} ({scope})")
    if not config.repos:
        print("  no repos: `workgraph agents brief repo add PATH [--branch B]`")
    for s in config.slots:
        print(f"  slot {s.name}: {','.join(s.days)} {s.start}-{s.end}")
    if nxt:
        print(f"next slot: {nxt[0]} at {nxt[1]:%a %Y-%m-%d %H:%M}")
    for key in ("last_run", "last_skip"):
        if state.get(key):
            print(f"{key}: {json.dumps(state[key])}")
    sch = data["schedule"]
    print(f"schedule: installed={sch['installed']} loaded={sch['loaded']}")
    print(f"output: {data['output']}")
    return 0


def _cmd_repo(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.repo_command == "add":
        config = cfg.add_repo(
            paths, Path(args.path), branch=args.branch, project=args.project
        )
        print(
            f"brief covers {len(config.repos)} repo(s); saved "
            f"{paths.display(cfg.config_path(paths))}"
        )
        return 0
    if args.repo_command == "remove":
        if not cfg.remove_repo(paths, Path(args.path)):
            print(f"not in the brief: {args.path}")
            return 1
        print(f"removed {args.path}")
        return 0
    for repo in cfg.load_config(paths).repos:
        branch = repo.branch or "(checked-out branch)"
        print(f"{paths.display(repo.path)}\t{branch}")
    return 0


def _cmd_slot(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.slot_command == "set":
        slot = cfg.Slot(args.name, cfg.parse_days(args.days), args.start, args.end)
        cfg.set_slot(paths, slot)
        print(f"slot {slot.name}: {','.join(slot.days)} {slot.start}-{slot.end}")
        return 0
    if args.slot_command == "remove":
        if not cfg.remove_slot(paths, args.name):
            print(f"no slot named {args.name}")
            return 1
        print(f"removed slot {args.name}")
        return 0
    for s in cfg.load_config(paths).slots:
        print(f"{s.name}\t{','.join(s.days)}\t{s.start}-{s.end}")
    return 0


def _cmd_schedule(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.action == "print":
        print(schedule.render_plist(paths), end="")
        return 0
    if args.action == "status":
        print(json.dumps(schedule.status(paths), indent=2))
        return 0
    if args.action == "install":
        dest = schedule.install(paths)
        print(
            f"installed {paths.display(dest)}: checks every 30 min, after wake and "
            "at login; writes only when a slot is due and you are at the Mac"
        )
        return 0
    removed = schedule.uninstall(paths)
    print("removed the brief schedule" if removed else "no brief schedule installed")
    return 0
