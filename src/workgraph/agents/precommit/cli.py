# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents precommit install|run|baseline|status`` (ADR-0074)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.precommit import config, hook, scan


def add_precommit_parser(asub: Any) -> None:
    p = asub.add_parser(
        "precommit",
        help="Pre-commit guard: secrets and data dumps stop before the commit",
    )
    sub = p.add_subparsers(dest="precommit_command", required=True)
    for name, text in (
        ("install", "Write .git/hooks/pre-commit (never overwrites a hook)"),
        ("run", "Check the staged changes (what the hook runs)"),
        ("baseline", "Write the reviewed baseline from the tracked tree (human-only)"),
        ("status", "Hook, scanner, name rules and baseline size"),
    ):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument(
            "repo", nargs="?", default=argparse.SUPPRESS, help="the repo (default: .)"
        )
        cmd.add_argument("--repo", default=".", help="same as REPO")
        cmd.add_argument("--json", action="store_true")


def cmd_run(root: Path, as_json: bool) -> int:
    conf = config.load(root)
    names = scan.name_refusals(root, conf)
    secrets: list[scan.Finding] = []
    scanner_error = ""
    if conf.scanner == "gitleaks":
        ok, message = scan.run_gitleaks(root, conf)
        scanner_error = "" if ok else message
    elif conf.scanner == "builtin":
        known = scan.load_baseline(root, conf)
        secrets = [f for f in scan.scan_staged(root) if f.fingerprint not in known]
    else:
        scanner_error = f"unknown scanner {conf.scanner!r}"
    blocked = bool(names or secrets or scanner_error or conf.problems)
    if (names or secrets) and not (scanner_error or conf.problems):
        # the gate's answer, not a failure (ADR-0099); a broken scanner or
        # config stays a failure
        from workgraph import featurelog

        featurelog.verdict(
            f"commit blocked: {len(names)} name(s), {len(secrets)} secret(s)"
        )
    if as_json:
        print(
            json.dumps(
                {
                    "ok": not blocked,
                    "names": [{"path": p, "why": w} for p, w in names],
                    "secrets": [f.to_json() for f in secrets],
                    "scanner": conf.scanner,
                    "scanner_error": scanner_error,
                    "problems": conf.problems,
                },
                indent=2,
            )
        )
        return 1 if blocked else 0
    for problem in conf.problems:
        print(f"pre-commit: {problem}", file=sys.stderr)
    if names:
        print("pre-commit: refused by name:", file=sys.stderr)
        for path, why in names:
            print(f"  {path}  -> {why}", file=sys.stderr)
        print(
            "  Unstage: git restore --staged <path>, and add it to .gitignore.",
            file=sys.stderr,
        )
    if secrets:
        print(
            "pre-commit: new secret(s) in the staged changes (values not shown):",
            file=sys.stderr,
        )
        for f in secrets:
            print(f"  {f.path}:{f.line}  {f.rule}", file=sys.stderr)
        print(
            "  Remove the value (use an env reference or a secret store). If it is a "
            "false positive, a person reviews it with `workgraph agents precommit "
            "baseline`.",
            file=sys.stderr,
        )
    if scanner_error:
        print(f"pre-commit: {scanner_error}", file=sys.stderr)
    if blocked:
        print(
            "pre-commit: commit blocked. Do not bypass with --no-verify.",
            file=sys.stderr,
        )
    return 1 if blocked else 0


def cmd_baseline(root: Path, as_json: bool) -> int:
    conf = config.load(root)
    findings = scan.scan_tree(root)
    path = scan.write_baseline(root, conf, findings)
    if as_json:
        print(
            json.dumps(
                {"baseline": str(path), "findings": [f.to_json() for f in findings]}
            )
        )
        return 0
    for f in findings:
        print(f"  {f.path}:{f.line}  {f.rule}")
    print(
        f"wrote {len(findings)} reviewed finding(s) to {path}. Check each one: a real "
        "secret must be rotated, not accepted. Commit the file after review."
    )
    return 0


def cmd_status(root: Path, as_json: bool) -> int:
    conf = config.load(root)
    info = {
        "repo": str(root),
        "hook_installed": hook.installed(root),
        "scanner": conf.scanner,
        "baseline": conf.baseline,
        "baseline_entries": len(scan.load_baseline(root, conf)),
        "refuse_names": [g for g, _ in conf.refuse],
        "allow_names": conf.allow,
        "problems": conf.problems,
    }
    if as_json:
        print(json.dumps(info, indent=2))
        return 0
    print(f"repo: {root}")
    shown = "yes" if info["hook_installed"] else "no (agents precommit install)"
    print(f"hook installed: {shown}")
    print(f"scanner: {conf.scanner}")
    print(f"baseline: {conf.baseline} ({info['baseline_entries']} entries)")
    print(f"refused names: {', '.join(g for g, _ in conf.refuse)}")
    print(f"allowed names: {', '.join(conf.allow)}")
    for problem in conf.problems:
        print(f"! {problem}")
    return 0


def cmd_precommit(args: argparse.Namespace, paths: HubPaths) -> int:
    del paths  # the guard lives in the repository
    try:
        root = hook.repo_top(Path(args.repo))
    except ValueError as exc:
        print(f"precommit: {exc}", file=sys.stderr)
        return 2
    command = args.precommit_command
    if command == "install":
        written, message = hook.install(root)
        print(
            json.dumps({"written": written, "message": message})
            if args.json
            else message
        )
        return 0
    if command == "run":
        return cmd_run(root, args.json)
    if command == "baseline":
        return cmd_baseline(root, args.json)
    return cmd_status(root, args.json)
