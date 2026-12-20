# SPDX-License-Identifier: Apache-2.0
"""The `workgraph agents backup` commands: run, check, status, restore, schedule
and prune.

Split out of :mod:`workgraph.agents.backup` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``backup.X`` reaches this code too."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from workgraph.agents import backup as _base
from workgraph.agents.context import HubPaths


# ---- CLI ----------------------------------------------------------------------
def add_backup_parser(
    asub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    backup = asub.add_parser(
        "backup", help="Back up the hub's portable core to your private git remote"
    )
    bsub = backup.add_subparsers(dest="backup_command", required=True)
    init = bsub.add_parser("init", help="Clone or start the local backup checkout")
    init.add_argument("--remote", required=True, help="Private git remote you own")
    init.add_argument("--checkout", type=Path, help="Default: ~/.agents-backup")
    init.add_argument(
        "--include",
        action="append",
        default=[],
        help="Extra path under $HOME to back up (repeatable), e.g. .mcp/lib",
    )
    run = bsub.add_parser("run", help="Export, filter, scan, commit on change, push")
    run.add_argument("--no-push", action="store_true", help="Commit only")
    run.add_argument(
        "--dry-run", action="store_true", help="Build and scan; write no checkout"
    )
    run.add_argument("--quiet", action="store_true", help="Print only problems")
    bsub.add_parser("status", help="Last run, last push, blocked files")
    check = bsub.add_parser(
        "check",
        help="Show what a backup run would do with these files (writes nothing)",
    )
    check.add_argument("targets", nargs="+", type=Path, metavar="PATH")
    check.add_argument("--json", action="store_true", help="Print JSON")
    restore = bsub.add_parser("restore", help="Restore a backup (dry run by default)")
    restore.add_argument("--from", dest="source", type=Path, help="Backup checkout")
    restore.add_argument("--apply", action="store_true", help="Write the changes")
    schedule = bsub.add_parser(
        "schedule", help="LaunchAgent: hourly, after wake and at login (macOS)"
    )
    schedule.add_argument("action", choices=["install", "uninstall", "status"])
    schedule.add_argument(
        "--print",
        dest="print_only",
        action="store_true",
        help="Print the command and plist instead of installing",
    )
    prune = bsub.add_parser("prune", help="Retention for ~/.mcp/backups (dry run)")
    prune.add_argument("--keep", type=int, default=_base.DEFAULT_KEEP)
    prune.add_argument("--days", type=float, default=_base.DEFAULT_DAYS)
    prune.add_argument("--yes", action="store_true", help="Delete the listed entries")


def cmd_backup(args: argparse.Namespace, paths: HubPaths) -> int:
    command = args.backup_command
    try:
        if command == "init":
            include = tuple(getattr(args, "include", None) or ())
            print(_base.init_backup(paths, args.remote, args.checkout, include))
            print("next: `workgraph agents backup run --dry-run`")
            return 0
        if command == "run":
            return _cmd_run(args, paths)
        if command == "status":
            print(json.dumps(_base.backup_status(paths), indent=2, sort_keys=True))
            for line in _base.backup_health(paths):
                print(f"! {line}")
            return 0
        if command == "restore":
            return _cmd_restore(args, paths)
        if command == "check":
            return _cmd_check(args, paths)
        if command == "schedule":
            return _cmd_schedule(args, paths)
        return _cmd_prune(args, paths)
    except _base.FilterMissingError as exc:
        print(f"agents backup: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"agents backup {command}: {exc}", file=sys.stderr)
        return 1


def _cmd_check(args: argparse.Namespace, paths: HubPaths) -> int:
    """Exit 0 when every file would be kept as is, 3 when any is filtered or
    blocked, so agents can run it before adding a path to ``--include``."""
    results = _base.check_paths(paths, list(args.targets))
    if args.json:
        print(json.dumps([r.to_json() for r in results], indent=2))
    else:
        for r in results:
            print(f"{r.verdict:<14} {r.path}")
            for hit in r.hits:
                print(f"    {hit}")
    return 0 if all(r.verdict == "kept" for r in results) else 3


def _cmd_run(args: argparse.Namespace, paths: HubPaths) -> int:
    result = _base.run_backup(paths, push=not args.no_push, dry_run=args.dry_run)
    report = paths.display(_base.report_path(paths))
    if result.blocked:
        print(
            f"agents backup: BLOCKED, nothing committed: {len(result.blocked)} "
            f"file(s) hold secret values. See {report}",
            file=sys.stderr,
        )
        from workgraph import featurelog

        # the secret scan's answer (a gate, like pre-commit), not a failure
        featurelog.verdict(
            f"agents backup: BLOCKED, {len(result.blocked)} file(s) hold secrets"
        )
        return 2
    if result.status == "dry-run":
        for rel in result.files:
            print(f"  + ~/{rel}")
        print(
            f"dry run: {result.included} file(s) would be backed up, "
            f"{result.excluded} left out (see {report})"
        )
        return 0
    if result.status == "committed-not-pushed" and not args.no_push:
        print(
            f"agents backup: committed locally, push failed: {result.error}",
            file=sys.stderr,
        )
        return _push_failed_exit(paths, str(result.error or ""))
    if not args.quiet:
        print(
            f"backup: {result.included} file(s), "
            f"{'changes committed' if result.committed else 'no changes'}, "
            f"{result.status}"
        )
    return 0


def _push_failed_exit(paths: HubPaths, error: str) -> int:
    """1, or 75 (``featurelog.LATER_EXIT``: run again later) when the push
    failed for want of the network: the commit is kept and the next run
    pushes it (05:42 on 2026-12-15, github.com did not resolve)."""
    from workgraph import featurelog
    from workgraph.agents.schedule import remedies

    try:
        found = remedies.match(paths, error)
    except ValueError:
        return 1
    return featurelog.LATER_EXIT if found and found.name == "network" else 1


def _cmd_restore(args: argparse.Namespace, paths: HubPaths) -> int:
    source = args.source
    if source is None:
        config = _base.load_config(paths)
        if config is None:
            raise ValueError("no backup configured; pass --from PATH")
        source = config.checkout
    source = source.expanduser().resolve()
    steps = _base.plan_restore(paths, source)
    for step in steps:
        print(f"{step.action:<13} ~/{step.rel}")
    print(
        f"\n{len(steps)} change(s). "
        + ("Applying." if args.apply else "Dry run: add --apply to write them.")
    )
    if not args.apply:
        return 0
    ctx = _base.apply_restore(paths, steps)
    for line in _base.restore_checklist(paths, source, ctx):
        print(line)
    return 0


def _cmd_schedule(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.action == "status":
        print(json.dumps(_base.schedule_status(paths), indent=2))
        return 0
    if args.print_only:
        verb = "install" if args.action == "install" else "uninstall"
        print(f"workgraph agents backup schedule {verb}")
        if args.action == "install":
            argv = " ".join(_base.schedule_argv())
            print(f"# runs hourly, after wake and at login: {argv}")
        return 0
    if args.action == "install":
        dest = _base.install_schedule(paths)
        print(
            f"installed {_base.BACKUP_LABEL} ({paths.display(dest)}): "
            "hourly, after wake and at login"
        )
        return 0
    removed = _base.uninstall_schedule(paths)
    print(f"{'removed' if removed else 'not installed:'} {_base.BACKUP_LABEL}")
    return 0


def _cmd_prune(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.keep < 1:
        raise ValueError("--keep must be at least 1")
    kept, delete = _base.prune_plan(paths, keep=args.keep, days=args.days)
    for entry in delete:
        print(f"delete  {paths.display(entry.path)}")
    print(
        f"{len(delete)} to delete, {len(kept)} kept "
        f"(newest {args.keep} per kind, and anything newer than {args.days:g} days)"
    )
    if delete and not args.yes:
        print("Dry run: add --yes to delete them.")
        return 0
    if delete:
        _base.apply_prune(delete)
        print(f"deleted {len(delete)}")
    return 0
