# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents learn source|scan|list|show|decide|check|status|forget``."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.learn import config as cfg
from workgraph.agents.learn import ledger, report, scan


def add_learn_parser(asub: Any) -> None:
    p = asub.add_parser(
        "learn",
        help="Turn tooling commits on a watched branch into product decisions",
    )
    sub = p.add_subparsers(dest="learn_command", required=True)

    src = sub.add_parser("source", help="Repos/branches to learn from")
    ssub = src.add_subparsers(dest="source_command", required=True)
    sadd = ssub.add_parser("add", help="Add or replace a source")
    sadd.add_argument("path")
    sadd.add_argument("--branch", required=True, help="branch or ref to learn from")
    sadd.add_argument("--base", default="", help="leave out commits also on this ref")
    sadd.add_argument("--name", help="source name (default: repo folder name)")
    sadd.add_argument("--exclude", action="append", default=[], help="glob, repeatable")
    srm = ssub.add_parser("remove")
    srm.add_argument("name")
    ssub.add_parser("list")
    plan = ssub.add_parser("plan", help="Folder whose markdown holds the plan item ids")
    plan.add_argument("plan_dir")

    sc = sub.add_parser(
        "scan", help="Add new commits to the ledger (local refs, no network)"
    )
    sc.add_argument("--source")
    sc.add_argument("--json", action="store_true")

    ls = sub.add_parser("list", help="Ledger rows")
    ls.add_argument("--source")
    ls.add_argument("--status", choices=sorted(ledger.STATUSES))
    ls.add_argument("--json", action="store_true")

    show = sub.add_parser("show", help="One row, with its files")
    show.add_argument("sha")
    show.add_argument("--source")

    dec = sub.add_parser("decide", help="Record a decision for one or more commits")
    dec.add_argument("shas", nargs="+")
    dec.add_argument("--as", dest="status", required=True,
                     choices=[s for s in ledger.STATUSES if s != "new"])  # fmt: skip
    dec.add_argument(
        "--item", default="", help="plan item or ADR id(s), e.g. E10 or ADR-0063"
    )
    dec.add_argument("--note", default="")
    dec.add_argument("--of", default="", help="for duplicate: the other commit")
    dec.add_argument("--by", default="", help="who decided (agent or person)")
    dec.add_argument("--source")
    dec.add_argument("--json", action="store_true")

    chk = sub.add_parser(
        "check", help="Exit 1 unless every commit is scanned and decided"
    )
    chk.add_argument("--json", action="store_true")
    chk.add_argument("--report", action="store_true", help="also write the report")

    st = sub.add_parser("status", help="Coverage per source, and the report path")
    st.add_argument("--json", action="store_true")

    fg = sub.add_parser("forget", help="Drop a row whose commit left the branch")
    fg.add_argument("source")
    fg.add_argument("sha")


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True))


def cmd_learn(args: argparse.Namespace, paths: HubPaths) -> int:
    try:
        return _dispatch(args, paths)
    except ValueError as exc:
        print(f"learn: {exc}")
        return 2


def _dispatch(args: argparse.Namespace, paths: HubPaths) -> int:
    command = args.learn_command
    config = cfg.load(paths)
    if command == "source":
        return _source(args, paths, config)
    if command == "scan":
        found = scan.scan(paths, config, args.source)
        check = scan.check(paths, config)
        report.write(paths, check)
        if args.json:
            added = {k: [r["sha"] for r in v] for k, v in found.added.items()}
            _print_json(
                {"added": added, "errors": found.errors, "check": check.to_json()}
            )
        else:
            for name, rows in found.added.items():
                print(f"{name}: {len(rows)} new commit(s)")
            for name, err in found.errors.items():
                print(f"{name}: ERROR {err}")
            print(
                f"{check.coverage}; report {paths.display(report.report_path(paths))}"
            )
        return 1 if found.errors else 0
    if command == "list":
        rows = ledger.rows(ledger.load(paths), args.source, args.status)
        if args.json:
            _print_json(rows)
            return 0
        for r in rows:
            item = f" [{r['item']}]" if r.get("item") else ""
            status = r.get("status", "new")
            subject = r.get("subject", "")
            print(f"{r['sha'][:9]} {status:13} {r['source']}: {subject}{item}")
        return 0
    if command == "show":
        hits = ledger.find(ledger.load(paths), args.sha, args.source)
        if not hits:
            print(f"learn: {args.sha} not in the ledger")
            return 1
        _print_json(hits[0])
        return 0
    if command == "decide":
        done = ledger.decide(
            paths, args.shas, args.status, item=args.item, note=args.note,
            of=args.of, by=args.by, source=args.source,
        )  # fmt: skip
        report.write(paths, scan.check(paths, config))
        if args.json:
            _print_json([{"sha": r["sha"], "status": r["status"]} for r in done])
        else:
            for r in done:
                print(f"{r['sha'][:9]} -> {r['status']} {r.get('item', '')}".rstrip())
        return 0
    if command == "check":
        result = scan.check(paths, config)
        if args.report:
            report.write(paths, result)
        if args.json:
            _print_json(result.to_json())
        else:
            print(f"{'ok' if result.ok else 'NOT ok'}: {result.coverage}")
            for p in result.problems:
                print(f"- {p}")
        return 0 if result.ok else 1
    if command == "status":
        return _status(args, paths, config)
    if command == "forget":
        row = scan.forget(paths, config, args.source, args.sha)
        print(f"forgot {row['sha'][:9]} {row.get('subject', '')}")
        return 0
    raise ValueError(f"unknown learn command {command}")


def _source(args: argparse.Namespace, paths: HubPaths, config: cfg.Config) -> int:
    sc = args.source_command
    if sc == "add":
        repo = cfg.Source(
            name=args.name or "", path=args.path, branch=args.branch,
            base=args.base, exclude=args.exclude,
        )  # fmt: skip
        if not repo.name:
            repo.name = repo.repo.resolve().name
        cfg.add_source(paths, repo)
        print(f"source {repo.name}: {repo.path} {repo.range}")
        return 0
    if sc == "remove":
        if not cfg.remove_source(paths, args.name):
            print(f"learn: no source named {args.name}")
            return 1
        print(f"removed {args.name}")
        return 0
    if sc == "plan":
        config.plan_dir = args.plan_dir
        cfg.save(paths, config)
        print(f"plan_dir {args.plan_dir}")
        return 0
    for s in config.sources:
        print(
            f"{s.name}: {s.path} {s.range}"
            + (f" exclude {s.exclude}" if s.exclude else "")
        )
    print(f"plan_dir: {config.plan_dir or '(not set)'}")
    return 0


def _status(args: argparse.Namespace, paths: HubPaths, config: cfg.Config) -> int:
    result = scan.check(paths, config)
    data = {
        "check": result.to_json(),
        "waiting": report.waiting_count(paths, config),
        "report": str(report.report_path(paths)),
        "sources": [vars(s) for s in config.sources],
        "plan_dir": config.plan_dir,
    }
    if args.json:
        _print_json(data)
    else:
        print(f"{'ok' if result.ok else 'NOT ok'}: {result.coverage}; "
              f"{data['waiting']} waiting; "
              f"report {paths.display(report.report_path(paths))}")  # fmt: skip
    return 0
