# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents bench run|compare|list|route`` (plan v4 E18, ADR-0075)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from workgraph.agents.bench import ledger, runner
from workgraph.agents.bench.cases import load_cases
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic


def add_bench_parser(asub: Any) -> None:
    p = asub.add_parser(
        "bench", help="Scored replay bench for prompts, skills and models"
    )
    sub = p.add_subparsers(dest="bench_command", required=True)
    run = sub.add_parser("run", help="Replay labelled cases and append one ledger line")
    run.add_argument("--cases", required=True, help="folder of *.json / *.yaml cases")
    run.add_argument("--suite", help="suite name (default: the cases folder name)")
    src = run.add_mutually_exclusive_group(required=True)
    src.add_argument("--prompt", help="prompt file")
    src.add_argument("--skill", help="hub skill name (its SKILL.md is the prompt)")
    run.add_argument(
        "--model", help="installed local model (or the label for --command)"
    )
    run.add_argument(
        "--command",
        dest="answer_command",  # "command" is the top-level subcommand
        help="user command: JSON on stdin, answer on stdout",
    )
    run.add_argument(
        "--requires",
        action="append",
        default=[],
        help="precondition (host:H, route:CIDR, command:ARGV, ac-power, ...)",
    )
    run.add_argument("--json", action="store_true")
    cmp_ = sub.add_parser(
        "compare", help="Delta against the best valid run (exit 1: worse)"
    )
    cmp_.add_argument("--suite", required=True)
    cmp_.add_argument("--run", default="", help="run id (default: the latest)")
    cmp_.add_argument("--json", action="store_true")
    ls = sub.add_parser("list", help="Runs of a suite")
    ls.add_argument("--suite")
    ls.add_argument("--json", action="store_true")
    route = sub.add_parser(
        "route", help="Best model per suite; --write pins it for a kind"
    )
    route.add_argument("--suite", required=True)
    route.add_argument("--kind", required=True, help="task kind in models.json routes")
    route.add_argument("--write", action="store_true")


def cmd_run(args: argparse.Namespace, paths: HubPaths) -> int:
    cases_dir = Path(args.cases).expanduser().resolve()
    try:
        cases = load_cases(cases_dir)
        text, file = runner.load_prompt(paths, args.prompt, args.skill)
        model, kind, argv = runner.runner_label(args.model, args.answer_command)
        answer = (
            runner.command_answer(argv)
            if kind == "command"
            else runner.model_answer(paths, model)
        )
    except (ValueError, OSError) as exc:
        print(f"bench run: {exc}", file=sys.stderr)
        return 2
    record = runner.run_suite(
        paths,
        suite=args.suite or cases_dir.name,
        cases=cases,
        cases_dir=cases_dir,
        prompt_text=text,
        prompt_file=file,
        model=model,
        runner=kind,
        answer=answer,
        requires=list(args.requires),
    )
    ledger.append(paths, record)
    if args.json:
        print(json.dumps(record, indent=2))
        return 0
    print(
        f"run {record['id']} suite {record['suite']} model {model}: "
        f"total {record['total']}"
    )
    for cid, s in record["scores"].items():
        miss = record["missed"].get(cid) or (
            [record["errors"][cid]] if cid in record["errors"] else []
        )
        print(f"  {cid:<32} {s:>6}" + (f"  missed: {', '.join(miss)}" if miss else ""))
    unproven = [k for k, v in record["preconditions"].items() if not v]
    print(
        "valid" if record["valid"] else f"INVALID (not proven: {', '.join(unproven)})"
    )
    return 0


def cmd_compare(args: argparse.Namespace, paths: HubPaths) -> int:
    try:
        result = ledger.compare(ledger.runs(paths, args.suite), args.run)
    except ValueError as exc:
        print(f"bench compare: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result.to_json(), indent=2))
        return 0 if result.accepted else 1
    best = result.best
    print(
        f"run {result.run['id']} total {result.run['total']}"
        + (
            f" vs best {best['id']} total {best['total']} (delta {result.delta:+})"
            if best
            else ""
        )
    )
    for cid, d in sorted(result.per_case.items(), key=lambda kv: kv[1]):
        if best and d:
            print(f"  {cid:<32} {d:+}")
    print(("ACCEPTED: " if result.accepted else "REJECTED: ") + result.reason)
    return 0 if result.accepted else 1


def cmd_list(args: argparse.Namespace, paths: HubPaths) -> int:
    history = ledger.runs(paths, args.suite)
    if args.json:
        print(json.dumps(history, indent=2))
        return 0
    for r in history:
        flag = "valid" if r.get("valid") else "invalid"
        print(
            f"{r.get('id')}  {r.get('suite'):<20} {r.get('model')!s:<24} "
            f"{r.get('total'):>6}  {flag}  {str(r.get('commit'))[:9]}"
        )
    if not history:
        print("no runs")
    return 0


def cmd_route(args: argparse.Namespace, paths: HubPaths) -> int:
    rows = ledger.best_by_model(ledger.runs(paths, args.suite))
    if not rows:
        print(f"bench route: no valid runs for suite {args.suite!r}", file=sys.stderr)
        return 1
    for model, total, rid in rows:
        print(f"  {model:<28} {total:>6}  ({rid})")
    top = rows[0]
    if len(rows) > 1 and rows[1][1] == top[1]:
        print(
            f"tie at {top[1]} between {top[0]} and {rows[1][0]}; not routing",
            file=sys.stderr,
        )
        return 1
    print(f"route {args.kind} -> {top[0]}")
    if args.write:
        from workgraph.agents.localmodels.policy import settings_path

        path = settings_path(paths)
        try:
            data = (
                json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            )
        except (OSError, ValueError) as exc:
            print(f"bench route: cannot read {path}: {exc}", file=sys.stderr)
            return 1
        data.setdefault("routes", {})[args.kind] = top[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps(data, indent=2) + "\n")
        print(f"wrote routes.{args.kind} in {paths.display(path)}")
    return 0


def cmd_bench(args: argparse.Namespace, paths: HubPaths) -> int:
    handler = {
        "run": cmd_run,
        "compare": cmd_compare,
        "list": cmd_list,
        "route": cmd_route,
    }[args.bench_command]
    return handler(args, paths)
