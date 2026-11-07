# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents`` subcommands (ADR-0042)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from workgraph.agents.context import HubPaths, SyncContext


def add_agents_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    agents = sub.add_parser(
        "agents",
        help=(
            "Share one MCP registry, skills folder and AGENTS.md across every "
            "IDE/AI agent on this machine (Claude Code, Cursor, VS Code, "
            "Junie, Kiro, Copilot CLI, Gemini, Codex)"
        ),
    )
    agents.add_argument(
        "--home", type=Path, default=None, help=argparse.SUPPRESS
    )  # tests / relocated hubs
    asub = agents.add_subparsers(dest="agents_command", required=True)

    sync = asub.add_parser(
        "sync", help="Import new servers, then push registry/skills/instructions"
    )
    sync.add_argument("--dry-run", action="store_true", help="Report, change nothing")
    proj = sync.add_mutually_exclusive_group()
    proj.add_argument(
        "--projects", dest="projects", action="store_true", default=None,
        help="Always scan project repos (default: at most once a minute)",
    )  # fmt: skip
    proj.add_argument(
        "--no-projects", dest="projects", action="store_false",
        help="Skip the project repo scan",
    )  # fmt: skip
    sync.add_argument("--quiet", action="store_true", help="Print nothing")
    sync.add_argument(
        "--notify",
        action="store_true",
        help="macOS notification when something changed",
    )

    asub.add_parser(
        "status", help="Show drift without changing anything (exit 1 when drift)"
    )

    approve = asub.add_parser(
        "approve",
        help="Approve MCP servers found in repo files (held in '_pending')",
    )
    approve.add_argument("names", nargs="*", help="Pending server names")
    approve.add_argument(
        "--skill",
        action="append",
        default=[],
        metavar="REPO/NAME",
        help="Approve a staged project skill (repeatable)",
    )
    approve.add_argument(
        "--list", action="store_true", help="Show pending servers and skills"
    )

    unhide = asub.add_parser(
        "unhide", help="Restore a repo's own agent files and stop hiding them"
    )
    target = unhide.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "repo", nargs="?", type=Path, help="Repo path, or repo name under the roots"
    )
    target.add_argument("--all", action="store_true", help="Every hidden repo")

    hide = asub.add_parser(
        "hide",
        help="Undo unhide now (sync also does it once the agent-file edit is pushed)",
    )
    hide_target = hide.add_mutually_exclusive_group(required=True)
    hide_target.add_argument(
        "repo", nargs="?", type=Path, help="Repo path, or repo name under the roots"
    )
    hide_target.add_argument("--all", action="store_true", help="Every unhidden repo")
    hide.add_argument(
        "--no-sync", action="store_true", help="Only update the config; skip the sync"
    )

    autosync = asub.add_parser(
        "autosync", help="Manage the LaunchAgent that syncs on change (macOS)"
    )
    autosync.add_argument("action", choices=["install", "uninstall", "status"])


def _paths(args: argparse.Namespace) -> HubPaths:
    return HubPaths(args.home.expanduser()) if args.home else HubPaths.default()


def cmd_agents(args: argparse.Namespace) -> int:
    paths = _paths(args)
    command = args.agents_command
    try:
        if command == "sync":
            return _cmd_sync(args, paths)
        if command == "status":
            return _cmd_status(paths)
        if command == "approve":
            return _cmd_approve(args, paths)
        if command == "unhide":
            return _cmd_unhide(args, paths)
        if command == "hide":
            return _cmd_hide(args, paths)
        return _cmd_autosync(args, paths)
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"agents {command}: {exc}", file=sys.stderr)
        return 1


def _cmd_sync(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.sync import run_sync

    report = run_sync(
        paths,
        dry_run=args.dry_run,
        projects=args.projects,
        notify=args.notify,
        echo=None if args.quiet else print,
    )
    if not args.quiet:
        if args.dry_run:
            print(f"dry run: {len(report.changes)} change(s) pending")
        else:
            print(f"{len(report.changes)} change(s); backups in {paths.backups_dir}")
    return 0


def _cmd_status(paths: HubPaths) -> int:
    from workgraph.agents.sync import run_sync

    report = run_sync(paths, dry_run=True, projects=True)
    for line in report.changes:
        print(f"drift: {line}")
    for line in report.warnings:
        print(f"warning: {line}")
    print("in sync" if not report.drift else f"{len(report.changes)} item(s) drifted")
    return 1 if report.drift else 0


def _cmd_approve(args: argparse.Namespace, paths: HubPaths) -> int:
    import json

    from workgraph.agents.mcp_clients import (
        approve_servers,
        load_registry,
        pending_servers,
    )
    from workgraph.agents.projects import approve_skill, pending_skills

    ctx = SyncContext(paths)
    registry = load_registry(paths)
    if args.list or not (args.names or args.skill):
        servers, skills = pending_servers(registry), pending_skills(ctx)
        if not servers and not skills:
            print("nothing pending")
        for name, entry in servers.items():
            print(f"server {name}: {json.dumps(entry)}")
        for ref in skills:
            repo, _, skill = ref.partition("/")
            where = paths.projects_dir / repo / "skills-pending" / skill
            print(f"skill {ref}: review {where}")
        return 0
    if args.names:
        approved = approve_servers(ctx, registry, args.names)
        print(f"approved server(s) {', '.join(approved)}; run `workgraph agents sync`")
    for ref in args.skill:
        digest = approve_skill(ctx, ref)
        print(f"approved skill {ref} (sha256 {digest[:12]}); installed globally")
    return 0


def _cmd_unhide(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.projects import hidden_repos, resolve_repo, unhide_project

    ctx = SyncContext(paths)
    repos = hidden_repos(ctx) if args.all else [resolve_repo(ctx, args.repo)]
    if not repos:
        print("no hidden repos")
    for repo in repos:
        for line in unhide_project(ctx, repo):
            print(f"{Path(repo).name}: {line}")
    return 0


def _cmd_hide(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.projects import (
        hide_project,
        load_project_config,
        resolve_repo,
    )
    from workgraph.agents.sync import run_sync

    ctx = SyncContext(paths)
    if args.all:
        repos = [Path(p) for p in load_project_config(ctx).unhidden_repos]
    else:
        repos = [resolve_repo(ctx, args.repo)]
    if not repos:
        print("no unhidden repos")
        return 0
    for repo in repos:
        for line in hide_project(ctx, repo):
            print(f"{Path(repo).name}: {line}")
    if not args.no_sync:
        report = run_sync(paths, projects=True)
        for line in report.changes:
            print(f"synced: {line}")
    return 0


def _cmd_autosync(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.autosync import (
        LEGACY_LABEL,
        autosync_status,
        install_autosync,
        uninstall_autosync,
    )

    if args.action == "install":
        result = install_autosync(paths)
        if result.retired_legacy:
            print(f"retired legacy LaunchAgent {LEGACY_LABEL}")
        print(f"installed {result.plist}")
    elif args.action == "uninstall":
        removed = uninstall_autosync(paths)
        print("removed" if removed else "already absent")
    else:
        for key, value in autosync_status(paths).items():
            print(f"{key}: {str(value).lower()}")
    return 0
