# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents plan check`` (plan v4 E17, ADR-0073)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from workgraph.agents.context import HubPaths
from workgraph.agents.hub.plan_tracker import (
    Result,
    find_trackers,
    freeze_blockers,
    load,
    repo_root,
    validate,
)
from workgraph.agents.plan.status_block import render, replace_block
from workgraph.state import write_text_atomic


def add_plan_parser(asub: Any) -> None:
    p = asub.add_parser("plan", help="Plan trackers: status checked against evidence")
    sub = p.add_subparsers(dest="plan_command", required=True)
    chk = sub.add_parser(
        "check", help="Check tracker.yaml files and the README status blocks"
    )
    chk.add_argument(
        "paths", nargs="*", help="trackers or folders (default: <repo>/docs)"
    )
    chk.add_argument("--write", action="store_true", help="regenerate status blocks")
    chk.add_argument("--tests", action="store_true", help="also run `test` evidence")
    chk.add_argument(
        "--strict",
        action="store_true",
        help="unverifiable checks and expired manual evidence fail",
    )
    chk.add_argument("--freeze", metavar="VERSION", help="can this version be frozen?")
    chk.add_argument("--json", action="store_true")


def _readme_problem(res: Result, write: bool) -> str:
    readme = res.tracker.parent / str(res.data.get("readme") or "README.md")
    if not readme.is_file():
        return f"README {readme.name} missing"
    text = readme.read_text(encoding="utf-8")
    try:
        new = replace_block(text, render(res.data))
    except ValueError as exc:
        return f"{readme.name}: {exc}"
    if new == text:
        return ""
    if write:
        write_text_atomic(readme, new)
        return ""
    return f"{readme.name} status block is out of date: run with --write"


def _prewrite(tracker: Path) -> None:
    try:
        data = load(tracker)
    except (OSError, ValueError, yaml.YAMLError):
        return  # validate reports it
    readme = tracker.parent / str(data.get("readme") or "README.md")
    try:
        text = readme.read_text(encoding="utf-8")
        new = replace_block(text, render(data))
    except (OSError, ValueError):
        return  # _readme_problem reports it
    if new != text:
        write_text_atomic(readme, new)


def run(
    targets: list[Path],
    *,
    write: bool = False,
    tests: bool = False,
    strict: bool = False,
) -> list[Result]:
    results = []
    for tracker in find_trackers(targets):
        if write:  # regenerate first, so `test` evidence sees the new block
            _prewrite(tracker)
        res = validate(tracker, tests=tests, strict=strict)
        if res.data:
            problem = _readme_problem(res, write)
            if problem:
                res.errors.append(problem)
        results.append(res)
    return results


def _print(res: Result, cwd: Path) -> None:
    try:
        shown = res.tracker.relative_to(cwd)
    except ValueError:
        shown = res.tracker
    counts = res.to_json()["counts"]
    summary = ", ".join(f"{s}={n}" for s, n in counts.items() if n)
    print(
        f"{shown} ({res.version or '?'}): "
        f"{'ok' if not res.errors else 'FAIL'}  {summary}"
    )
    for kind, rows in (
        ("ERROR", res.errors),
        ("WARN", res.warnings),
        ("UNVERIFIABLE", res.unverifiable),
        ("SKIPPED", res.skipped),
    ):
        for row in rows:
            print(f"  {kind:<12} {row}")


def cmd_plan(args: argparse.Namespace, paths: HubPaths) -> int:
    del paths  # trackers live in repositories, not in the hub
    cwd = Path.cwd()
    targets = [Path(p) for p in args.paths] or [repo_root(cwd) / "docs"]
    results = run(targets, write=args.write, tests=args.tests, strict=args.strict)
    if not results:
        print(f"plan check: no tracker.yaml under {', '.join(map(str, targets))}")
        return 1
    rc = 1 if any(r.errors for r in results) else 0
    if args.freeze:
        mine = [r for r in results if r.version == args.freeze]
        if not mine:
            print(f"plan check: no tracker with version {args.freeze!r}")
            return 1
        blockers = [b for r in mine for b in freeze_blockers(r)]
        if args.json:
            print(json.dumps({"version": args.freeze, "can_freeze": not blockers,
                              "blockers": blockers}, indent=2))  # fmt: skip
        elif blockers:
            print(f"{args.freeze} cannot be frozen:")
            for b in blockers:
                print(f"  - {b}")
        else:
            print(
                f"{args.freeze} can be frozen: set `state: frozen` in its tracker, run "
                "`plan check --write`, commit, then tag it yourself (this command "
                "never tags)"
            )
        return 1 if blockers else 0
    if args.json:
        print(json.dumps([r.to_json() for r in results], indent=2))
    else:
        for res in results:
            _print(res, cwd)
    return rc
