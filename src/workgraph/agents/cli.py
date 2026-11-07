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

    lessons = asub.add_parser(
        "lessons", help="Record and promote lessons from mistakes (ADR-0044)"
    )
    lsub = lessons.add_subparsers(dest="lessons_command", required=True)
    ladd = lsub.add_parser(
        "add", help="Record a mistake and its fix (agents call this)"
    )
    ladd.add_argument(
        "--component", required=True, help="rules | skill:NAME | mcp:NAME ..."
    )
    ladd.add_argument("--mistake", required=True)
    ladd.add_argument("--fix", required=True)
    ladd.add_argument(
        "--session", default="", help="Session id, to count distinct runs"
    )
    llist = lsub.add_parser("list", help="Show lessons, most repeated first")
    llist.add_argument(
        "--all", action="store_true", help="Include applied and rejected"
    )
    llist.add_argument("--component", default=None)
    lpro = lsub.add_parser("promote", help="Approve: write into the skill or AGENTS.md")
    lpro.add_argument("id")
    lrej = lsub.add_parser("reject", help="Discard a lesson")
    lrej.add_argument("id")

    doctor = asub.add_parser(
        "doctor", help="Find what would confuse an agent (exit 1 on errors)"
    )
    doctor.add_argument("--json", action="store_true", help="Machine-readable output")

    mcpu = asub.add_parser(
        "mcp-update", help="Update locally installed official MCP packages (ADR-0045)"
    )
    mcpu.add_argument(
        "--check", action="store_true", help="Report only; install nothing"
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
        if command == "lessons":
            return _cmd_lessons(args, paths)
        if command == "doctor":
            return _cmd_doctor(args, paths)
        if command == "mcp-update":
            return _cmd_mcp_update(args, paths)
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


def _cmd_lessons(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents import lessons as les

    sub = args.lessons_command
    if sub == "add":
        lid, count = les.add_lesson(
            paths, args.component, args.mistake, args.fix, args.session
        )
        ready = " (recurring: ready to promote)" if count >= les.READY_COUNT else ""
        print(f"lesson {lid}: seen {count}x{ready}")
    elif sub == "list":
        items = les.list_lessons(paths, None if args.all else "pending")
        items = [i for i in items if args.component in (None, i[1]["component"])]
        if not items:
            print("no lessons")
        for lid, e in items:
            mark = (
                "*"
                if e["count"] >= les.READY_COUNT and e["status"] == "pending"
                else " "
            )
            print(f"{mark} {lid} {e['status']:8} {e['count']}x [{e['component']}]")
            print(f"    mistake: {e['mistake']}\n    fix:     {e['fix']}")
    elif sub == "promote":
        target = les.promote_lesson(SyncContext(paths), args.id)
        print(f"promoted {args.id} into {paths.display(target)}")
    else:
        les.reject_lesson(paths, args.id)
        print(f"rejected {args.id}")
    return 0


def _cmd_doctor(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents import doctor as doc

    findings = doc.run_doctor(paths)
    print(doc.to_json(findings) if args.json else "\n".join(doc.render(findings)))
    return 1 if any(f.level == "error" for f in findings) else 0


def _cmd_mcp_update(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.mcp_update import update_mcp_packages

    ctx = SyncContext(paths, dry_run=args.check, echo=print)
    update_mcp_packages(ctx, apply=not args.check)
    for line in ctx.warnings:
        print(f"warning: {line}")
    return 0
