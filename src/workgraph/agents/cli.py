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

    init = asub.add_parser(
        "init",
        help="Choose which AI clients the hub manages; preview, then sync",
    )
    init.add_argument(
        "--clients",
        default=None,
        help="Comma-separated client names (default: ask; installed ones)",
    )
    init.add_argument(
        "--yes", action="store_true", help="Write without asking for confirmation"
    )

    uninstall = asub.add_parser(
        "uninstall",
        help="Remove what the hub put into AI clients (dry run unless --yes)",
    )
    uninstall.add_argument(
        "--client",
        action="append",
        default=[],
        help="Only this client (repeatable; default: every managed client)",
    )
    uninstall.add_argument("--yes", action="store_true", help="Apply the removal")

    restore = asub.add_parser(
        "restore", help="List hub backups, or copy one back (dry run unless --yes)"
    )
    restore.add_argument("stamp", nargs="?", help="Backup folder name to restore")
    restore.add_argument("--yes", action="store_true", help="Copy the files back")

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

    todo = asub.add_parser("todo", help="Steps only the developer can do (ADR-0049)")
    tsub = todo.add_subparsers(dest="todo_command", required=True)
    tadd = tsub.add_parser("add", help="Record a step that needs the developer")
    tadd.add_argument("--title", required=True)
    tadd.add_argument(
        "--command", dest="step_command", default="", help="Exact command to run"
    )
    tadd.add_argument("--why", default="", help="Why it needs a human")
    tadd.add_argument("--after", default="", help="Id of a step that comes first")
    tlist = tsub.add_parser("list", help="Open steps, oldest first")
    tlist.add_argument("--all", action="store_true", help="Include closed steps")
    for verb, state in (("done", "done"), ("drop", "dropped")):
        tclose = tsub.add_parser(verb, help=f"Mark a step {state} (developer only)")
        tclose.add_argument("id")

    doctor = asub.add_parser(
        "doctor", help="Find what would confuse an agent (exit 1 on errors)"
    )
    doctor.add_argument("--json", action="store_true", help="Machine-readable output")

    mcp = asub.add_parser("mcp", help="Test, list, add and remove MCP servers")
    msub = mcp.add_subparsers(dest="mcp_command", required=True)
    mlist = msub.add_parser("list", help="Servers with risk labels and last test")
    mlist.add_argument("--json", action="store_true")
    mtest = msub.add_parser(
        "test", help="Start servers and list their tools (records ~/.mcp/health.json)"
    )
    mtest.add_argument("names", nargs="*", help="Servers (default: all)")
    mtest.add_argument("--timeout", type=float, default=30.0)
    mtest.add_argument("--call", default=None, help="Also call this tool (one server)")
    mtest.add_argument("--args", default="{}", help="JSON arguments for --call")
    madd = msub.add_parser("add", help="Add a server (validated, backed up, synced)")
    madd.add_argument("name")
    target = madd.add_mutually_exclusive_group(required=True)
    target.add_argument("--command", dest="server_command")
    target.add_argument("--url")
    madd.add_argument("--arg", action="append", default=[], help="Repeatable")
    madd.add_argument("--env", action="append", default=[], metavar="K=V")
    madd.add_argument("--header", action="append", default=[], metavar="K=V")
    madd.add_argument(
        "--env-from",
        action="append",
        default=[],
        metavar="K=REF",
        help="keychain:<service>/<account> or cmd:<provider>/<ref>",
    )
    madd.add_argument("--requires", action="append", default=[], metavar="HOST:PORT")
    madd.add_argument("--network", default="", help="Name of what --requires needs")
    madd.add_argument("--environment", action="append", default=[])
    madd.add_argument("--access", choices=["read-only", "read-write"])
    madd.add_argument(
        "--enforced-by", choices=["server-flag", "credential", "label-only"]
    )
    madd.add_argument("--clients", choices=["all", "guarded-only"])
    madd.add_argument("--note", default="")
    madd.add_argument("--skip", action="append", default=[], metavar="CLIENT")
    madd.add_argument("--replace", action="store_true")
    madd.add_argument("--test", action="store_true", help="Test it after adding")
    madd.add_argument("--no-sync", action="store_true")
    mrm = msub.add_parser("remove", help="Remove a server from registry and clients")
    mrm.add_argument("name")
    mrm.add_argument("--no-sync", action="store_true")
    mrun = msub.add_parser(
        "run", help="Resolve env_from secrets and exec the server (clients call this)"
    )
    mrun.add_argument("name")

    conn = asub.add_parser(
        "connections", help="Data connections for IDE database tools (ADR-0054)"
    )
    csub = conn.add_subparsers(dest="conn_command", required=True)
    csub.add_parser("list", help="Connections (no secrets)")
    cadd = csub.add_parser("add", help="Add or replace a connection")
    cadd.add_argument("name")
    cadd.add_argument(
        "--kind",
        required=True,
        choices=["mongodb", "redis", "kafka", "mysql", "postgres"],
    )
    cadd.add_argument("--host", action="append", required=True, help="Repeatable")
    cadd.add_argument("--port", type=int)
    cadd.add_argument("--database", default="")
    cadd.add_argument("--username", default="")
    cadd.add_argument(
        "--secret", default=None, help="keychain:<svc>/<acct> or cmd:<p>/<ref>"
    )
    cadd.add_argument("--tls-ca", default=None)
    cadd.add_argument("--tls-cert", default=None)
    cadd.add_argument("--tls-key", default=None)
    cadd.add_argument("--tls", action="store_true", help="TLS without a custom CA")
    cadd.add_argument("--environment", action="append", default=[])
    cadd.add_argument(
        "--access", choices=["read-only", "read-write"], default="read-only"
    )
    crm = csub.add_parser("remove", help="Remove a connection")
    crm.add_argument("name")
    capply = csub.add_parser(
        "apply",
        help="Write connections into IDE tools that take them without a password",
    )
    capply.add_argument("--tool", action="append", default=[], help="Only these tools")
    capply.add_argument("--yes", action="store_true", help="Write (default: dry run)")
    crec = csub.add_parser("recipe", help="Ready-to-paste fields for the other tools")
    crec.add_argument("name", nargs="?")
    crev = csub.add_parser("reveal", help="Print the password (developer only)")
    crev.add_argument("name")
    cmcp = csub.add_parser("mcp", help="Suggested MCP registry entry for a connection")
    cmcp.add_argument("name")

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
        if command == "init":
            return _cmd_init(args, paths)
        if command == "uninstall":
            return _cmd_uninstall(args, paths)
        if command == "restore":
            return _cmd_restore(args, paths)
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
        if command == "todo":
            return _cmd_todo(args, paths)
        if command == "mcp-update":
            return _cmd_mcp_update(args, paths)
        if command == "mcp":
            return _cmd_mcp(args, paths)
        if command == "connections":
            return _cmd_connections(args, paths)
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
            for line in restart_hint(report.changes):
                print(line)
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


def _ask(prompt: str) -> str | None:
    """A line from the terminal, or None when stdin is not interactive."""
    if not sys.stdin.isatty():
        return None
    try:
        return input(prompt)
    except EOFError:
        return None


def _cmd_init(args: argparse.Namespace, paths: HubPaths) -> int:
    import shutil

    from workgraph.agents.clientset import (
        installed_clients,
        known_clients,
        load_enabled,
        save_enabled,
    )
    from workgraph.agents.sync import run_sync

    installed = installed_clients(paths)
    current = load_enabled(paths)
    print(f"installed AI clients: {', '.join(installed) or 'none found'}")
    if current is not None:
        print(f"managed now (hub.json): {', '.join(sorted(current)) or 'none'}")
    if args.clients is not None:
        chosen = [c.strip() for c in args.clients.split(",") if c.strip()]
    else:
        default = sorted(current) if current is not None else installed
        answer = _ask(f"clients to manage [{','.join(default)}]: ")
        if answer is None:
            print("not a terminal: pass --clients a,b (and --yes) to choose")
            return 2
        chosen = [c.strip() for c in answer.split(",") if c.strip()] or default
    known = known_clients(paths)
    unknown = sorted(set(chosen) - set(known))
    if unknown:
        print(f"unknown client(s): {', '.join(unknown)}; " f"known: {', '.join(known)}")
        return 2
    selection = frozenset(chosen)
    preview = run_sync(
        paths,
        dry_run=True,
        projects=False,
        clients=selection,
        claude_bin=shutil.which("claude"),
    )
    print(f"\npreview for: {', '.join(sorted(selection)) or 'no clients'}")
    for line in preview.changes or ["nothing to change"]:
        print(f"  {line}")
    for line in preview.warnings:
        print(f"  warning: {line}")
    if not args.yes:
        answer = _ask("write this? [y/N]: ")
        if answer is None:
            print("not a terminal: re-run with --yes to write")
            return 0
        if answer.strip().lower() not in {"y", "yes"}:
            print("nothing written")
            return 0
    save_enabled(SyncContext(paths), sorted(selection))
    report = run_sync(paths, projects=False, clients=selection)
    print(
        f"hub.json saved; {len(report.changes)} change(s); "
        f"backups in {paths.backups_dir}"
    )
    print("undo any time with `workgraph agents uninstall`")
    return 0


def _cmd_uninstall(args: argparse.Namespace, paths: HubPaths) -> int:
    import shutil

    from workgraph.agents.lifecycle import uninstall_hub

    ctx = SyncContext(paths, dry_run=not args.yes, claude_bin=shutil.which("claude"))
    report = uninstall_hub(ctx, args.client or None)
    verb = "removed" if args.yes else "would remove"
    print(f"{verb}:")
    for line in report.actions or ["nothing (no hub-managed content found)"]:
        print(f"  {line}")
    for line in report.warnings:
        print(f"warning: {line}")
    if not args.yes:
        print("dry run: add --yes to apply (every file is backed up first)")
    else:
        print(
            f"backups in {ctx.backup_root}; undo with "
            f"`workgraph agents restore {ctx.stamp} --yes`"
        )
    return 0


def _cmd_restore(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.lifecycle import list_backups, restore_backup

    if not args.stamp:
        backups = list_backups(paths)
        if not backups:
            print("no backups")
        for folder in backups:
            count = sum(1 for p in folder.rglob("*") if p.is_file())
            print(f"{folder.name}  ({count} file(s))")
        return 0
    pairs = restore_backup(paths, args.stamp, apply=args.yes)
    verb = "restored" if args.yes else "would restore"
    for _item, original in pairs:
        print(f"{verb} {paths.display(original)}")
    if not pairs:
        print("nothing to restore")
    elif not args.yes:
        print("dry run: add --yes to copy these back")
    return 0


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


def _cmd_todo(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents import todo

    sub = args.todo_command
    if sub == "add":
        iid, created = todo.add_item(
            paths, args.title, args.step_command, args.why, args.after
        )
        print(f"step {iid} {'recorded' if created else 'already recorded'}")
        return 0
    if sub == "list":
        items = todo.list_items(paths, include_closed=args.all)
        if not items:
            print("no open steps")
        for iid, item in items:
            waits = todo.blocked_by(paths, iid)
            state = item["status"] + (f", after {waits}" if waits else "")
            print(f"{iid} [{state}] {item['created']}  {item['title']}")
            if item.get("command"):
                print(f"    run: {item['command']}")
            if item.get("why"):
                print(f"    why: {item['why']}")
        return 0
    todo.close_item(paths, args.id, "done" if sub == "done" else "dropped")
    print(f"step {args.id} {'done' if sub == 'done' else 'dropped'}")
    return 0


def _cmd_doctor(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents import doctor as doc

    findings = doc.run_doctor(paths)
    print(doc.to_json(findings) if args.json else "\n".join(doc.render(findings)))
    return 1 if any(f.level == "error" for f in findings) else 0


def _pairs(items: list[str], what: str) -> dict[str, str]:
    out = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise ValueError(f"{what} {item!r}: expected KEY=VALUE")
        out[key] = value
    return out


def _cmd_mcp(args: argparse.Namespace, paths: HubPaths) -> int:
    import json

    from workgraph.agents import mcp_admin, mcp_probe
    from workgraph.agents.mcp_clients import load_registry

    sub = args.mcp_command
    if sub == "run":
        return mcp_admin.run_server(paths, args.name)
    if sub == "list":
        servers = load_registry(paths).servers
        health = mcp_probe.load_health(paths)
        rows = []
        for name, entry in sorted(servers.items()):
            block = mcp_admin.risk(entry)
            record = health.get(name, {})
            rows.append(
                {
                    "name": name,
                    "transport": "remote" if "url" in entry else "stdio",
                    "environments": block.get("environments", []),
                    "access": block.get("access", ""),
                    "enforced_by": block.get("enforced_by", ""),
                    "clients": mcp_admin.client_scope(entry),
                    "secrets_at_launch": bool(entry.get("env_from")),
                    "last_test": record.get("status", ""),
                    "tested_at": record.get("checked_at", ""),
                }
            )
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        for r in rows:
            env = "/".join(r["environments"]) or "-"
            test = f"{r['last_test']} {r['tested_at'][:16]}".strip() or "never tested"
            print(
                f"{r['name']:28} {r['transport']:6} {env:14} "
                f"{r['access'] or '-':10} {test}"
            )
        return 0
    if sub == "test":
        if args.call:
            if len(args.names) != 1:
                raise ValueError("--call needs exactly one server name")
            return _mcp_call(paths, args.names[0], args.call, args.args, args.timeout)
        results = mcp_probe.probe_registry(
            paths, args.names or None, timeout=args.timeout
        )
        bad = 0
        for res in results:
            extra = (
                f" ({res.tools} tools, {res.seconds}s)" if res.status == "ok" else ""
            )
            flaky = " [flaky: answered on retry]" if res.flaky else ""
            error = f": {res.error}" if res.error else ""
            print(f"{res.status:11} {res.name}{extra}{flaky}{error}")
            bad += res.status == mcp_probe.FAILED
        print(f"results saved to {paths.display(mcp_probe.health_path(paths))}")
        return 1 if bad else 0
    ctx = SyncContext(paths)
    if sub == "add":
        new_entry: dict[str, object] = {}
        if args.server_command:
            new_entry["command"] = args.server_command
            new_entry["args"] = list(args.arg)
        else:
            new_entry["url"] = args.url
        if args.env:
            new_entry["env"] = _pairs(args.env, "--env")
        if args.header:
            new_entry["headers"] = _pairs(args.header, "--header")
        if args.env_from:
            new_entry["env_from"] = _pairs(args.env_from, "--env-from")
        if args.requires:
            reqs: list[dict[str, str]] = []
            for target in args.requires:
                req = {"tcp": target}
                if args.network:
                    req["network"] = args.network
                reqs.append(req)
            new_entry["requires"] = reqs
        risk_block: dict[str, object] = {}
        if args.environment:
            risk_block["environments"] = list(args.environment)
        for key, value in (
            ("access", args.access),
            ("enforced_by", args.enforced_by),
            ("clients", args.clients),
            ("notes", args.note),
        ):
            if value:
                risk_block[key] = value
        if risk_block:
            new_entry["workgraph"] = risk_block
        if args.skip:
            new_entry["skip"] = list(args.skip)
        mcp_admin.add_server(ctx, args.name, new_entry, replace=args.replace)
        print(f"added {args.name} to {paths.display(paths.registry)}")
    else:
        touched = mcp_admin.remove_server(ctx, args.name)
        where = ", ".join(touched) if touched else "no client copies"
        print(f"removed {args.name} (from {where}); it will not be re-imported")
    if not args.no_sync:
        _print_sync(paths)
    if sub == "add" and args.test:
        result = mcp_probe.probe_registry(paths, [args.name])[0]
        print(f"test: {result.status} {result.error or f'({result.tools} tools)'}")
        return 0 if result.status != mcp_probe.FAILED else 1
    return 0


def _mcp_call(
    paths: HubPaths, name: str, tool: str, raw_args: str, timeout: float
) -> int:
    """``mcp test NAME --call TOOL``: read tools only, never production."""
    import json

    from workgraph.agents import guard, mcp_admin, mcp_probe
    from workgraph.agents.mcp_clients import load_registry

    entry = load_registry(paths).servers.get(name)
    if entry is None:
        raise ValueError(f"{name} is not in the registry")
    if mcp_admin.is_production(entry):
        raise ValueError(f"{name} is labelled production; --call is refused")
    if guard.classify_mcp(f"mcp__{name}__{tool}") is not None:
        raise ValueError(
            f"{tool} looks like it changes data; --call runs read tools only "
            "(call it from an agent, where the guard asks first)"
        )
    arguments = json.loads(raw_args)
    if not isinstance(arguments, dict):
        raise ValueError("--args must be a JSON object")
    result = mcp_probe.probe_server(
        name, entry, paths, timeout=timeout, call=(tool, arguments)
    )
    if result.status != mcp_probe.OK:
        print(f"{result.status}: {result.error}")
        return 1
    print(result.call_output)
    return 0


def _print_sync(paths: HubPaths) -> None:
    from workgraph.agents.sync import run_sync

    report = run_sync(paths, projects=False)
    print(f"{len(report.changes)} change(s) synced")
    for line in restart_hint(report.changes):
        print(line)


def restart_hint(changes: list[str]) -> list[str]:
    """Clients whose MCP section changed must restart to load it."""
    import re as _re

    clients = sorted(
        {m.group(1) for c in changes if (m := _re.match(r"^([\w-]+): \+", c))}
    )
    if not clients:
        return []
    return [
        f"restart to load the new MCP servers: {', '.join(clients)} "
        "(Claude Code: new session or /mcp)"
    ]


def _cmd_connections(args: argparse.Namespace, paths: HubPaths) -> int:
    import json

    from workgraph.agents import connections as cx

    sub = args.conn_command
    conns = cx.load_connections(paths)
    if sub == "list":
        if not conns:
            print("no connections (add one with `workgraph agents connections add`)")
        for name, c in sorted(conns.items()):
            env = "/".join(c.get("environments", [])) or "-"
            held = "secret ref" if c.get("secret") else "no secret"
            print(f"{name:28} {c['kind']:8} {env:14} {', '.join(c['hosts'])}  ({held})")
        return 0
    if sub == "add":
        tls = {
            k: v
            for k, v in (
                ("ca", args.tls_ca),
                ("cert", args.tls_cert),
                ("key", args.tls_key),
            )
            if v
        }
        entry: dict[str, object] = {
            "kind": args.kind,
            "hosts": list(args.host),
            "environments": list(args.environment),
            "access": args.access,
        }
        for key, value in (
            ("port", args.port),
            ("database", args.database),
            ("username", args.username),
            ("secret", args.secret),
        ):
            if value:
                entry[key] = value
        if tls:
            entry["tls"] = tls
        elif args.tls:
            entry["tls"] = {"enabled": True}
        conns[args.name] = cx.validate(args.name, entry)
        cx.save_connections(SyncContext(paths), conns)
        print(f"saved {args.name}; next: `workgraph agents connections apply`")
        return 0
    if sub == "remove":
        if conns.pop(args.name, None) is None:
            raise ValueError(f"no connection {args.name!r}")
        cx.save_connections(SyncContext(paths), conns)
        print(f"removed {args.name} (editor entries stay until you delete them)")
        return 0
    if sub == "apply":
        ctx = SyncContext(paths, dry_run=not args.yes)
        lines = cx.apply_settings(ctx, conns, tools=args.tool or None)
        verb = "wrote" if args.yes else "would write"
        for line in lines or ["nothing to write"]:
            print(f"{verb}: {line}")
        if not args.yes:
            print("dry run: add --yes (each file is backed up first)")
        print("other tools: `workgraph agents connections recipe`")
        return 0
    if sub == "recipe":
        names = [args.name] if args.name else sorted(conns)
        for name in names:
            if name not in conns:
                raise ValueError(f"no connection {name!r}")
            print("\n".join(cx.recipe(name, conns[name])))
        return 0
    if sub == "reveal":
        print(cx.reveal(paths, args.name))
        return 0
    if args.name not in conns:
        raise ValueError(f"no connection {args.name!r}")
    suggestion = cx.mcp_suggestion(args.name, conns[args.name])
    if suggestion is None:
        print(
            f"no official MCP server mapping for kind {conns[args.name]['kind']!r} yet"
        )
        return 0
    print(json.dumps({args.name: suggestion}, indent=2))
    print(
        "review it, then add it with `workgraph agents mcp add` (or edit servers.json)"
    )
    return 0


def _cmd_mcp_update(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.mcp_update import update_mcp_packages

    ctx = SyncContext(paths, dry_run=args.check, echo=print)
    update_mcp_packages(ctx, apply=not args.check)
    for line in ctx.warnings:
        print(f"warning: {line}")
    return 0
