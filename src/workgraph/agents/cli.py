# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents`` subcommands (ADR-0042)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from workgraph import clock
from workgraph.agents.cli_mcp import _cmd_connections as _cmd_connections
from workgraph.agents.cli_mcp import _cmd_mcp as _cmd_mcp
from workgraph.agents.cli_mcp import _cmd_mcp_update as _cmd_mcp_update
from workgraph.agents.cli_mcp import _mcp_call as _mcp_call
from workgraph.agents.cli_mcp import _pairs as _pairs
from workgraph.agents.cli_parser import _add_server_args as _add_server_args
from workgraph.agents.cli_parser import _connection_kinds as _connection_kinds
from workgraph.agents.cli_parser import add_agents_parser as add_agents_parser
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.terminal import ask as _ask
from workgraph.agents.terminal import restart_hint as restart_hint


def _paths(args: argparse.Namespace) -> HubPaths:
    return HubPaths(args.home.expanduser()) if args.home else HubPaths.default()


def cmd_agents(args: argparse.Namespace) -> int:
    paths = _paths(args)
    command = args.agents_command
    try:
        from workgraph.agents import mcp_install

        handled = mcp_install.dispatch_part2(args, paths)
        if handled is not None:
            return handled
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
        if command == "office":
            return _cmd_office(args, paths)
        if command == "skills":
            return _cmd_skills(args, paths)
        if command == "mcp-update":
            return _cmd_mcp_update(args, paths)
        if command == "mcp":
            return _cmd_mcp(args, paths)
        if command == "connections":
            return _cmd_connections(args, paths)
        if command == "work":
            from workgraph.agents import worklog

            return worklog.cmd_work(args, paths)  # type: ignore[no-any-return]
        if command == "components":
            from workgraph.agents import components

            return components.cmd(args, paths)
        if command == "feedback":
            from workgraph.agents import feedback

            return feedback.cmd(args, paths)
        if command == "backup":
            from workgraph.agents import backup

            return backup.cmd_backup(args, paths)  # type: ignore[no-any-return]
        if command == "trigger":
            from workgraph.agents import trigger

            return trigger.cmd_trigger(args, paths)
        if command == "setup":
            from workgraph.agents import setup_plan

            return setup_plan.cmd_setup(args, paths)
        if command == "bundle":
            from workgraph.agents import bundle

            return bundle.cmd_bundle(args, paths)
        if command == "gate":
            from workgraph.agents import mcp_wrap

            return mcp_wrap.cmd_gate(args, paths)
        if command == "session":
            from workgraph.agents import review

            return review.cmd_session(args, paths)
        if command == "review":
            from workgraph.agents import review

            return review.cmd_review(args, paths)
        if command == "split-doc":
            from workgraph.agents import split_doc

            return split_doc.cmd_split_doc(args, paths)
        if command == "lint":
            from workgraph.agents import lint

            return lint.cmd_lint(args, paths)
        if command in ("models", "delegate"):
            from workgraph.agents.localmodels import cli as models_cli

            if command == "models":
                return models_cli.cmd_models(args, paths)
            return models_cli.cmd_delegate(args, paths)
        if command == "pending":
            from workgraph.agents import pending

            return pending.cmd_pending(args, paths)
        if command == "brief":
            from workgraph.agents.brief import cli as brief_cli

            return brief_cli.cmd_brief(args, paths)
        if command == "goal":
            from workgraph.agents import goalsync

            return goalsync.cmd_goal(args, paths)
        if command in ("study", "career"):
            from workgraph.agents import goalsync

            goalsync.ensure(paths)  # follow the latest goal file first
        if command == "study":
            from workgraph.agents.study import cli as study_cli

            return study_cli.cmd_study(args, paths)
        if command == "career":
            from workgraph.agents.career import cli as career_cli

            return career_cli.cmd_career(args, paths)
        if command == "evolve":
            from workgraph.agents.evolve import cli as evolve_cli

            return evolve_cli.cmd_evolve(args, paths)
        if command == "search":
            from workgraph.agents import hub_search

            return hub_search.cmd_search(args, paths)
        if command == "learn":
            from workgraph.agents.learn import cli as learn_cli

            return learn_cli.cmd_learn(args, paths)
        if command == "plan":
            from workgraph.agents.plan import cli as plan_cli

            return plan_cli.cmd_plan(args, paths)
        if command == "precommit":
            from workgraph.agents.precommit import cli as precommit_cli

            return precommit_cli.cmd_precommit(args, paths)
        if command == "bench":
            from workgraph.agents.bench import cli as bench_cli

            return bench_cli.cmd_bench(args, paths)
        if command == "preflight":
            from workgraph.agents import source_preflight

            return source_preflight.cmd_preflight(args, paths)
        if command == "schedule":
            from workgraph.agents.schedule import cli as schedule_cli

            return schedule_cli.cmd_schedule(args, paths)
        if command == "health":
            from workgraph.agents.health import cli as health_cli

            return health_cli.cmd_health(args, paths)
        if command == "adopt":
            from workgraph.agents import adopt

            return adopt.cmd_adopt(args, paths)
        if command == "handoff":
            from workgraph.agents.handoff import cli as handoff_cli

            return handoff_cli.cmd_handoff(args, paths)
        if command == "improve":
            from workgraph.agents.improve import cli as improve_cli

            return improve_cli.cmd_improve(args, paths)
        if command == "verify-text":
            from workgraph.agents import verify_text

            return verify_text.cmd_verify_text(args, paths)
        return _cmd_autosync(args, paths)
    except BrokenPipeError:
        raise  # the output's reader quit (`| head`): __main__.main decides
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
    from workgraph.agents.clientset import load_enabled
    from workgraph.agents.hook_health import rule_only

    try:
        enabled = load_enabled(paths)
    except (ValueError, OSError):
        enabled = None
    for client, behaviours in sorted(rule_only(paths).items()):
        if enabled is not None and client not in enabled:
            continue
        print(f"rules only: {client}: {', '.join(behaviours)}")
    print("in sync" if not report.drift else f"{len(report.changes)} item(s) drifted")
    return 1 if report.drift else 0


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
        print(f"unknown client(s): {', '.join(unknown)}; known: {', '.join(known)}")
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
        try:
            lid, count = les.add_lesson(
                paths, args.component, args.mistake, args.fix, args.session
            )
        except ValueError as exc:  # the text was refused: an answer, not a failure
            from workgraph import featurelog

            featurelog.verdict(f"agents lessons: {exc}")
            raise
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {"id": lid, "count": count, "ready": count >= les.READY_COUNT}
                )
            )
            return 0
        ready = " (recurring: ready to promote)" if count >= les.READY_COUNT else ""
        print(f"lesson {lid}: seen {count}x{ready}")
        if args.component == "rules":
            from workgraph.agents import components

            hits = components.suggest(paths, f"{args.mistake} {args.fix}")
            if hits:
                print(
                    "hint: this lesson names files of "
                    + ", ".join(f"skill:{h}" for h in hits)
                    + f"; route it there with `workgraph agents lessons retag {lid} "
                    f"skill:{hits[0]}`"
                )
    elif sub == "retag":
        new = les.retag_lesson(paths, args.id, args.component)
        print(f"lesson {args.id} -> {new} [{args.component}] (still pending)")
    elif sub == "suggest":
        from workgraph.agents import components

        comps = components.load(paths)
        rows = []
        for lid, e in les.list_lessons(paths, "pending"):
            if e["component"] != "rules":
                continue
            hits = components.suggest(paths, f"{e['mistake']} {e['fix']}", comps)
            if hits:
                rows.append({"id": lid, "to": [f"skill:{h}" for h in hits],
                             "mistake": e["mistake"][:120]})  # fmt: skip
        if getattr(args, "json", False):
            print(json.dumps(rows, indent=2))
        for r in [] if getattr(args, "json", False) else rows:
            print(f"{r['id']} -> {', '.join(r['to'])}\n    {r['mistake']}")
        if not getattr(args, "json", False):
            print(f"{len(rows)} pending 'rules' lesson(s) name a component skill")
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
    elif sub == "groups":
        from workgraph.agents.lesson_groups import pending_groups

        groups = pending_groups(paths)
        if getattr(args, "json", False):
            print(json.dumps([
                {"group": g.gid, "component": g.component, "seen": g.seen,
                 "words": g.words[:6], "lessons": [lid for lid, _ in g.members]}
                for g in groups
            ], indent=2))  # fmt: skip
            return 0
        if not groups:
            print("no pending lessons")
        for g in groups:
            print(f"{g.gid} [{g.component}] {len(g.members)} lesson(s), seen "
                  f"{g.seen}x; words: {', '.join(g.words[:6])}")  # fmt: skip
            for lid, e in g.members:
                print(f"    {lid} {e['count']}x {e['mistake'][:100]}")
        return 0
    elif sub == "review" and getattr(args, "group", False):
        if not sys.stdin.isatty():
            print(
                "lessons review is interactive; run it in a terminal", file=sys.stderr
            )
            return 2
        return _review_lesson_groups(paths)
    elif sub == "review":
        if not sys.stdin.isatty():
            print(
                "lessons review is interactive; run it in a terminal", file=sys.stderr
            )
            return 2
        for lid, e in les.list_lessons(paths, "pending"):
            print(f"\n{lid} {e['count']}x [{e['component']}]")
            print(f"  mistake: {e['mistake']}\n  fix:     {e['fix']}")
            raw = _ask("[p]romote, [r]eject, [s]kip, [q]uit? ")
            answer = raw.strip().lower() if raw is not None else None
            if answer in ("p", "promote"):
                target = les.promote_lesson(SyncContext(paths), lid)
                print(f"  promoted into {paths.display(target)}")
            elif answer in ("r", "reject"):
                les.reject_lesson(paths, lid)
                print("  rejected")
            elif answer in ("q", "quit", None):
                break
    else:
        ids = _lesson_ids(args, paths)
        for lid in ids:
            if sub == "promote":
                target = les.promote_lesson(SyncContext(paths), lid)
                print(f"promoted {lid} into {paths.display(target)}")
            else:
                les.reject_lesson(paths, lid)
                print(f"rejected {lid}")
    return 0


def _lesson_ids(args: argparse.Namespace, paths: HubPaths) -> list[str]:
    from workgraph.agents.lesson_groups import find_group

    if bool(args.id) == bool(getattr(args, "group", None)):
        raise ValueError("give one lesson id or --group GID")
    if args.id:
        return [args.id]
    return [lid for lid, _ in find_group(paths, args.group).members]


def _review_lesson_groups(paths: HubPaths) -> int:
    from workgraph.agents import lessons as les
    from workgraph.agents.lesson_groups import pending_groups

    def decide(lid: str, answer: str) -> None:
        if answer == "p":
            target = les.promote_lesson(SyncContext(paths), lid)
            print(f"  {lid} promoted into {paths.display(target)}")
        else:
            les.reject_lesson(paths, lid)
            print(f"  {lid} rejected")

    for group in pending_groups(paths):
        print(f"\n{group.gid} [{group.component}] {len(group.members)} lesson(s), "
              f"seen {group.seen}x")  # fmt: skip
        for lid, e in group.members:
            print(f"  {lid} {e['count']}x mistake: {e['mistake']}\n"
                  f"  {' ' * len(lid)}     fix:     {e['fix']}")  # fmt: skip
        raw = _ask(
            "[p]romote all, [r]eject all, split one by one [x], [s]kip, [q]uit? "
        )
        answer = (raw or "q").strip().lower()[:1]
        if answer == "q":
            break
        if answer in ("p", "r"):
            for lid, _ in group.members:
                decide(lid, answer)
        elif answer == "x":
            for lid, e in group.members:
                one = _ask(f"  {lid} {e['mistake'][:70]} [p]romote/[r]eject/[s]kip? ")
                pick = (one or "s").strip().lower()[:1]
                if pick in ("p", "r"):
                    decide(lid, pick)
    return 0


def _cmd_office(args: argparse.Namespace, paths: HubPaths) -> int:
    import shlex

    from workgraph.agents import officequeue as oq

    sub = args.office_command
    if sub == "add":
        argv = (
            [a for a in args.argv if a != "--"]
            if args.argv[:1] == ["--"]
            else args.argv
        )
        try:
            item = oq.add(paths, list(argv), args.why, first=args.first)
        except ValueError as exc:
            from workgraph import featurelog

            featurelog.verdict(f"not queued: {exc}")  # refused input, not a failure
            print(f"not queued: {exc}", file=sys.stderr)
            return 2
        added = oq.ensure_job(paths)
        print(f"queued {item['id']}: {shlex.join(item['argv'])}")
        if added:
            print(f"scheduled job {oq.JOB} added: runs it on the next office day")
        return 0
    if sub == "import-todos":
        got = oq.from_todos(paths)
        if got:
            oq.ensure_job(paths)
        for item in got:
            print(f"queued {item['id']} (todo {item.get('todo', '')[:8]}): "
                  f"{shlex.join(item['argv'])}")  # fmt: skip
        print(f"{len(got)} todo command(s) wait for the office day")
        return 0
    if sub == "list":
        rows = oq.items(paths, all_=args.all)
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        for r in rows:
            tail = f" exit {r['exit']}" if "exit" in r else ""
            print(f"{r['id']}  {r['status']:<8}{tail}  {shlex.join(r['argv'])}")
        if not rows:
            print("nothing waits for the office day")
        return 0
    report = oq.run_due(paths, log=print)
    if report["closed"]:
        print(f"office queue waits: {report['closed']}")
        return 0
    failed = [r for r in report["ran"] if r["exit"] not in (0, oq.RETRY_LATER)]
    later = [r for r in report["ran"] if r["exit"] == oq.RETRY_LATER]
    print(
        f"office queue: ran {len(report['ran'])}, {len(failed)} failed"
        + (f", {len(later)} continue on the next run" if later else "")
    )
    return 1 if failed else 0


def _cmd_todo(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents import todo

    sub = args.todo_command
    if sub == "add":
        iid, created = todo.add_item(
            paths, args.title, args.step_command, args.why, args.after, args.kind
        )
        if getattr(args, "json", False):
            print(json.dumps({"id": iid, "created": created}))
            return 0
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
            if item.get("kind") == "run-and-paste":
                print(f"    then: workgraph agents todo done {iid} --output FILE")
        return 0
    if sub == "show":
        found = dict(todo.list_items(paths, include_closed=True)).get(args.id)
        if found is None:
            print(f"no step {args.id}", file=sys.stderr)
            return 1
        for key in ("title", "status", "kind", "command", "why", "created", "closed"):
            if found.get(key):
                print(f"{key + ':':9}{found[key]}")
        output = todo.read_output(paths, args.id)
        if output is not None:
            print("output:\n" + output)
        return 0
    if sub == "age":
        return _cmd_todo_age(args, paths)
    output = None
    if sub == "done" and args.output is not None:
        output = (
            sys.stdin.read()
            if str(args.output) == "-"
            else args.output.read_text(encoding="utf-8", errors="replace")
        )
    todo.close_item(
        paths, args.id, "done" if sub == "done" else "dropped", output=output
    )
    print(f"step {args.id} {'done' if sub == 'done' else 'dropped'}")
    return 0


def _cmd_todo_age(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents import review_rank as rr

    if args.answer:
        iid, answer = args.answer
        done = rr.answer_aged(paths, iid, answer, snooze_days=args.snooze_days)
        print(f"step {iid}: {done}")
        return 0
    aged = rr.aged_todos(paths, days=args.days)
    if args.json:
        print(json.dumps([
            {"id": iid, "title": item.get("title", ""), "age_days": round(age)}
            for iid, item, age in aged
        ], indent=2))  # fmt: skip
        return 0
    if not aged:
        print(f"no open step older than {args.days} days waits for an answer")
        return 0
    interactive = sys.stdin.isatty()
    for iid, item, age in aged:
        print(f"{iid} ({age:.0f} days) {item.get('title', '')}")
        if not interactive:
            print(f"    answer: workgraph agents todo age --answer {iid} "
                  "keep|drop|snooze")  # fmt: skip
            continue
        raw = _ask("  still needed? [k]eep, [d]rop, [s]nooze, [q]uit: ")
        pick = (raw or "q").strip().lower()[:1]
        if pick == "q":
            break
        answer = {"k": "keep", "d": "drop", "s": "snooze"}.get(pick)
        if answer:
            print("  " + rr.answer_aged(paths, iid, answer,
                                        snooze_days=args.snooze_days))  # fmt: skip
    return 0


def _cmd_skills(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.skill_archive import archive, finished_skills

    if args.skills_command in ("park", "unpark"):
        from workgraph.agents.skill_park_cli import cmd

        return cmd(args, paths)

    found = finished_skills(paths)
    if args.json:
        print(json.dumps([
            {"skill": f.name, "path": str(f.path), "reason": f.reason} for f in found
        ], indent=2))  # fmt: skip
        if not args.yes:
            return 0
    elif not found:
        print("no finished e2e skill found")
        return 0
    else:
        for f in found:
            print(f"{f.name}: {f.reason}")
    if not args.yes:
        print(f"dry run: {len(found)} skill(s); move them with "
              "`workgraph agents skills archive --merged --yes`")  # fmt: skip
        return 0
    for dest in archive(paths, found):
        print(f"archived -> {paths.display(dest)}")
    return 0


def _cmd_doctor(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents import doctor as doc

    if getattr(args, "watch_modes", None):
        from workgraph.agents import mode_watch

        if args.watch_modes in ("on", "off"):
            mode_watch.set_enabled(paths, args.watch_modes == "on")
        state = mode_watch.status(paths)
        if args.json:
            print(json.dumps(state, indent=2))
        else:
            print(f"secret-file mode watch: {'on' if state['enabled'] else 'off'} "
                  f"({state['watched']} file(s) watched, "
                  f"{state['restores_logged']} restore(s) logged)")  # fmt: skip
            for row in state["too_open"]:
                print(f"  too open: {row['path']} is {row['actual']}, "
                      f"expected {row['expected']}")  # fmt: skip
        return 0
    if getattr(args, "measure_hooks", False):
        from workgraph.agents.hook_health import measure

        result = measure(paths)
        for client, events in sorted(result["clients"].items()):
            for event, row in sorted(events.items()):
                print(f"{client:8} {event:14} {row['count']} hook(s) "
                      f"{row['total_ms']} ms")  # fmt: skip

    findings = doc.run_doctor(paths)
    import contextlib

    with contextlib.suppress(OSError):  # `health status` shows the hub checks

        from workgraph.agents.health import providers as _hp

        _hp.save_doctor(paths, findings, clock.local())
    print(doc.to_json(findings) if args.json else "\n".join(doc.render(findings)))
    return 1 if any(f.level == "error" for f in findings) else 0
