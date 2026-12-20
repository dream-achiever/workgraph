# SPDX-License-Identifier: Apache-2.0
"""The `workgraph agents work` commands: start, claim, log, next-done, status,
harvest, resume, list and show.

Split out of :mod:`workgraph.agents.worklog` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``worklog.X`` reaches this code too."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from workgraph.agents import worklog as _base
from workgraph.agents.context import HubPaths


def add_work_parser(asub: Any) -> argparse.ArgumentParser:
    """Register ``work`` and its subcommands on the ``agents`` subparsers.

    Every subcommand takes ``--json`` (machine interface, product plan v3
    principle 13): one JSON object on stdout, and on failure a non-zero exit
    with ``{"error": ...}``.
    """
    work: argparse.ArgumentParser = asub.add_parser(
        "work", help="Shared work log: continue another agent's work"
    )
    work.add_argument("--project", help="Project name (default: current git repo)")
    wsub = work.add_subparsers(dest="work_command", required=True)

    def sub(name: str, help_text: str) -> argparse.ArgumentParser:
        parser: argparse.ArgumentParser = wsub.add_parser(name, help=help_text)
        parser.add_argument("--json", action="store_true", help="Print JSON")
        # Also accepted after the subcommand; SUPPRESS keeps the value given
        # before it when this one is absent.
        parser.add_argument("--project", default=argparse.SUPPRESS, help="Project name")
        return parser

    start = sub("start", "New item owned by you; prints its id")
    start.add_argument("title")
    start.add_argument("--ticket", default="")
    for flag in ("next", "file", "gap"):
        start.add_argument(f"--{flag}", action="append", default=[], metavar="TEXT")
    start.add_argument(
        "--title-trim",
        action="store_true",
        help="Cut a long title at a word; keep the full text as the first next step",
    )
    start.add_argument("--quiet", action="store_true", help="Print the id only")
    claim = sub("claim", "Take an item (another claim holds 2 h)")
    claim.add_argument("id")
    claim.add_argument("--force", action="store_true", help="Take over a live claim")
    log = sub("log", "Record done steps, next steps, gaps, files")
    log.add_argument("id")
    for flag in ("done", "next", "gap", "file", "note"):
        log.add_argument(f"--{flag}", action="append", default=[], metavar="TEXT")
    nd = sub("next-done", "Tick off next step number N")
    nd.add_argument("id")
    nd.add_argument("n", type=int)
    status = sub("status", "Set the status")
    status.add_argument("id")
    status.add_argument("status", choices=_base.STATUSES)
    status.add_argument("--reason", default="")
    hv = sub("harvest", "Record what you learned into component skills")
    hv.add_argument("id")
    hv.add_argument("--extend", action="append", default=[], metavar="SKILL")
    hv.add_argument("--create", action="append", default=[], metavar="SKILL")
    hv.add_argument(
        "--skip",
        action="append",
        default=[],
        nargs=2,
        metavar=("SKILL", "REASON"),
        help="Nothing reusable learned for SKILL",
    )
    hv.add_argument("--skip-unmapped", default="", metavar="REASON")
    hv.add_argument("--skip-all", default="", metavar="REASON")
    sub("resume", "Open items in this project, in full")
    lst = sub("list", "Open items, one line each")
    lst.add_argument("--all", action="store_true", help="Include done items")
    lst.add_argument("--everywhere", action="store_true", help="Every project")
    show = sub("show", "One item as markdown")
    show.add_argument("id")
    return work


def _warn(warnings: list[str]) -> None:
    for line in warnings:
        print(f"warning: {line}", file=sys.stderr)


def _emit(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True))


def cmd_work(
    args: argparse.Namespace, paths: HubPaths, now: dt.datetime | None = None
) -> int:
    """Run one ``agents work`` subcommand; return the exit code."""
    as_json = bool(getattr(args, "json", False))
    try:
        moved = _base.migrate_hub_aliases(paths)
        if moved and not as_json:
            print(
                f"note: moved {len(moved)} item(s) from agents/agent-hub into "
                f"project {_base.HUB_PROJECT!r} (backup in "
                f"{paths.display(paths.backups_dir)})",
                file=sys.stderr,
            )
        # through the old module: a patch of worklog._dispatch still applies
        return cast(int, _base._dispatch(args, paths, now, as_json))
    except (ValueError, OSError) as exc:
        if isinstance(exc, ValueError):
            # an answer to the input (unknown id, unchanged skill), not a
            # failure of the tool (ADR-0099); OSError stays a failure
            from workgraph import featurelog

            featurelog.verdict(f"agents work {args.work_command}: {exc}")
        if as_json:
            _emit({"error": str(exc), "command": args.work_command})
        print(f"agents work {args.work_command}: {exc}", file=sys.stderr)
        return 1


def _dispatch(
    args: argparse.Namespace,
    paths: HubPaths,
    now: dt.datetime | None,
    as_json: bool = False,
) -> int:
    sub = args.work_command
    explicit = getattr(args, "project", None)
    hub_dir = paths.agents_dir
    if sub == "start":
        cwd = Path.cwd()
        project, warning = _base.resolve_project(cwd, explicit, hub_dir=hub_dir)
        if warning:
            _warn([warning])
        item = _base.start_item(
            paths,
            args.title,
            project,
            ticket=args.ticket or "",
            branch=_base._git(cwd, "rev-parse", "--abbrev-ref", "HEAD"),
            repo_path=_base._git(cwd, "rev-parse", "--show-toplevel") or str(cwd),
            next_steps=getattr(args, "next", []) or [],
            files=getattr(args, "file", []) or [],
            gaps=getattr(args, "gap", []) or [],
            title_trim=bool(getattr(args, "title_trim", False)),
            now=now,
        )
        if as_json:
            _emit(
                {
                    "id": item["id"],
                    "project": item["project"],
                    "status": item["status"],
                    "title": item["title"],
                    "next": len(_base._pending(item)),
                }
            )
        else:
            print(item["id"])
        return 0
    if sub == "claim":
        item, warnings = _base.claim_item(paths, args.id, force=args.force, now=now)
        _warn(warnings)
        if as_json:
            _emit({**_summary(item, now), "warnings": warnings})
        else:
            print(_base.to_markdown(item, now=now))
        return 0
    if sub == "log":
        item, warnings = _base.log_item(
            paths,
            args.id,
            done=args.done,
            next_steps=args.next,
            gaps=args.gap,
            files=args.file,
            notes=args.note,
            now=now,
        )
        _warn(warnings)
        if as_json:
            _emit({**_summary(item, now), "warnings": warnings})
        else:
            print(f"logged on {args.id}")
        return 0
    if sub == "next-done":
        step = _base.next_done(paths, args.id, args.n, now=now)
        if as_json:
            _emit({"id": args.id, "done": step.get("text", "")})
        else:
            print(f"done: {step.get('text', '')}")
        return 0
    if sub == "status":
        item = _base.set_status(
            paths, args.id, args.status, reason=args.reason, now=now
        )
        if as_json:
            _emit(_summary(item, now))
        else:
            print(f"{args.id} -> {args.status}")
        return 0
    if sub == "harvest":
        return _harvest_cmd(args, paths, now, as_json)
    if sub == "show":
        item = _base.get_item(paths, args.id)
        if as_json:
            _emit(_summary(item, now, full=True))
        else:
            print(_base.to_markdown(item, now=now))
        return 0
    project = _base.project_name(explicit=explicit, hub_dir=hub_dir)
    if sub == "resume":
        items = _base.open_items(paths, project)
        if as_json:
            _emit({"project": project, "items": [_summary(i, now) for i in items]})
            return 0
        if not items:
            print(
                f"No open work for {project}. Start one with: "
                'workgraph agents work start "<title>"'
            )
            return 0
        print(f"# Open work in {project} (oldest first)\n")
        for item in items:
            print(_base.to_markdown(item, now=now) + "\n")
        print(
            "Take one with `workgraph agents work claim <id>`. Leave items another "
            "agent claimed unless the claim expired."
        )
        return 0
    everywhere = args.everywhere
    items = _base._all_items(
        paths, None if everywhere else project, include_done=args.all
    )
    if as_json:
        _emit(
            {
                "project": None if everywhere else project,
                "items": [_summary(i, now) for i in items],
            }
        )
        return 0
    if not items:
        where = "" if everywhere else f" for {project}"
        print(f"No {'' if args.all else 'open '}work recorded{where}.")
        return 0
    for item in items:
        mark = "*" if _base.claim_live(item, now) else ""
        print(
            f"{item.get('id')}  {item.get('status', ''):<11} "
            f"{str(item.get('project', ''))[:22]:<22} "
            f"{(item.get('owner') or '-') + mark:<8} next:{len(_base._pending(item))}  "
            f"{str(item.get('title', ''))[:70]}"
        )
    print("(* = claimed right now)")
    return 0


def _harvest_cmd(
    args: argparse.Namespace,
    paths: HubPaths,
    now: dt.datetime | None,
    as_json: bool,
) -> int:
    from workgraph.agents import components

    item, gaps = _base.harvest_item(
        paths,
        args.id,
        extend=args.extend,
        create=args.create,
        skip=[(n, r) for n, r in args.skip],
        skip_unmapped=args.skip_unmapped,
        skip_all=args.skip_all,
        now=now,
    )
    res = components.resolve(
        paths, [str(f) for f in item.get("files", [])], str(item.get("repo_path") or "")
    )
    if as_json:
        _emit(
            {
                "id": item["id"],
                "owned": res.owned,
                "unmapped": res.unmapped,
                "harvest": item.get("harvest", []),
                "gaps": gaps,
            }
        )
        return 0
    for name, files in sorted(res.owned.items()):
        print(f"{name}: {', '.join(files[:4])}")
    if res.unmapped:
        print(f"(no component skill): {', '.join(res.unmapped[:6])}")
    for h in item.get("harvest", []):
        print(
            f"decided: {h['decision']} {h['component']} {h.get('reason', '')}".rstrip()
        )
    if gaps:
        print("still needed before done:")
        for gap in gaps:
            print(f"- {gap}")
        print(
            "Write what you verified into the skill (skill component-skill-author), "
            "then: --extend SKILL | --create SKILL | --skip SKILL REASON"
        )
    else:
        print("harvest complete; the item can be closed")
    return 0


def _summary(
    item: Mapping[str, Any], now: dt.datetime | None, *, full: bool = False
) -> dict[str, Any]:
    """One item for ``--json``; ``full`` adds done steps, notes and history."""
    out: dict[str, Any] = {
        "id": item.get("id"),
        "project": item.get("project"),
        "status": item.get("status"),
        "title": item.get("title"),
        "ticket": item.get("ticket") or None,
        "owner": item.get("owner") or None,
        "claim_live": _base.claim_live(item, now),
        "branch": item.get("branch") or None,
        "blocked_reason": item.get("blocked_reason") or None,
        "next": [_base._text(n) for n in _base._pending(item)],
        "gaps": [_base._text(g) for g in item.get("gaps", [])],
        "files": [str(f) for f in item.get("files", [])],
        "harvest": list(item.get("harvest", [])),
        "updated": item.get("updated") or item.get("created"),
    }
    if full:
        out["done"] = [_base._text(d) for d in item.get("done", [])]
        out["notes"] = [_base._text(n) for n in item.get("notes", [])]
        out["history"] = list(item.get("history", []))
    return out
