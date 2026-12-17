# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents`` subcommands (ADR-0042)."""

from __future__ import annotations

import argparse
import json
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
    ladd.add_argument("--json", action="store_true", help="Print JSON")
    llist = lsub.add_parser("list", help="Show lessons, most repeated first")
    llist.add_argument(
        "--all", action="store_true", help="Include applied and rejected"
    )
    llist.add_argument("--component", default=None)
    lpro = lsub.add_parser("promote", help="Approve: write into the skill or AGENTS.md")
    lpro.add_argument("id", nargs="?")
    lpro.add_argument("--group", default=None, help="Every lesson of one group")
    lrej = lsub.add_parser("reject", help="Discard a lesson")
    lrej.add_argument("id", nargs="?")
    lrej.add_argument("--group", default=None, help="Every lesson of one group")
    lret = lsub.add_parser(
        "retag", help="Route a pending lesson to another component (stays pending)"
    )
    lret.add_argument("id")
    lret.add_argument("component", help="skill:NAME | rules | mcp:NAME ...")
    lsug = lsub.add_parser(
        "suggest", help="Pending 'rules' lessons that name a component skill's files"
    )
    lsug.add_argument("--json", action="store_true", help="Print JSON")
    lgrp = lsub.add_parser(
        "groups", help="Pending lessons grouped by component and shared words"
    )
    lgrp.add_argument("--json", action="store_true", help="Print JSON")

    office = asub.add_parser(
        "office", help="Commands that wait for the next office day, then run alone"
    )
    osub = office.add_subparsers(dest="office_command", required=True)
    oadd = osub.add_parser("add", help="Queue one workgraph command for the office day")
    oadd.add_argument("--why", default="", help="Why it waits")
    oadd.add_argument(
        "--first",
        action="store_true",
        help="run it before every other queued command (moves a queued copy)",
    )
    oadd.add_argument("argv", nargs=argparse.REMAINDER, help="-- workgraph ...")
    olist = osub.add_parser("list", help="Queued commands (--all: with finished ones)")
    olist.add_argument("--all", action="store_true")
    olist.add_argument("--json", action="store_true")
    osub.add_parser("import-todos", help="Queue open todos refused only for the day")
    osub.add_parser("run", help="Run the queue now if it is an office day in hours")

    todo = asub.add_parser("todo", help="Steps only the developer can do (ADR-0049)")
    tsub = todo.add_subparsers(dest="todo_command", required=True)
    tadd = tsub.add_parser("add", help="Record a step that needs the developer")
    tadd.add_argument("--title", required=True)
    tadd.add_argument(
        "--command", dest="step_command", default="", help="Exact command to run"
    )
    tadd.add_argument("--why", default="", help="Why it needs a human")
    tadd.add_argument("--after", default="", help="Id of a step that comes first")
    tadd.add_argument(
        "--kind",
        choices=["step", "run-and-paste"],
        default="step",
        help="run-and-paste: the developer attaches the command's output",
    )
    tadd.add_argument("--json", action="store_true", help="Print JSON")
    tshow = tsub.add_parser("show", help="One step, with any attached output")
    tshow.add_argument("id")
    tlist = tsub.add_parser("list", help="Open steps, oldest first")
    tlist.add_argument("--all", action="store_true", help="Include closed steps")
    tage = tsub.add_parser(
        "age", help="Steps older than 30 days: keep, drop or snooze (asked once)"
    )
    tage.add_argument("--days", type=int, default=30)
    tage.add_argument("--json", action="store_true", help="Print JSON")
    tage.add_argument(
        "--answer",
        nargs=2,
        metavar=("ID", "keep|drop|snooze"),
        default=None,
        help="Answer for one step without the prompt (developer only)",
    )
    tage.add_argument("--snooze-days", type=int, default=14)
    for verb, state in (("done", "done"), ("drop", "dropped")):
        tclose = tsub.add_parser(verb, help=f"Mark a step {state} (developer only)")
        tclose.add_argument("id")
        if verb == "done":
            tclose.add_argument(
                "--output",
                type=Path,
                default=None,
                help="File with the command's output, for the next agent ('-': stdin)",
            )

    from workgraph.agents import backup as _backup
    from workgraph.agents import review as _review
    from workgraph.agents import worklog as _worklog

    _worklog.add_work_parser(asub)
    from workgraph.agents import components as _components

    _components.add_parser(asub)
    from workgraph.agents import feedback as _feedback

    _feedback.add_parser(asub)
    _backup.add_backup_parser(asub)
    _review.add_review_parsers(asub)
    from workgraph.agents import mcp_wrap as _mcp_wrap

    _mcp_wrap.add_gate_parser(asub)
    from workgraph.agents.bundle import add_bundle_parser
    from workgraph.agents.setup_plan import add_setup_parser

    add_setup_parser(asub)
    add_bundle_parser(asub)
    from workgraph.agents.trigger import add_trigger_parser

    add_trigger_parser(asub)
    from workgraph.agents.verify_text import add_verify_parser

    add_verify_parser(asub)
    from workgraph.agents.lint import add_lint_parser

    add_lint_parser(asub)
    from workgraph.agents.split_doc import add_split_parser

    add_split_parser(asub)
    from workgraph.agents.pending import add_pending_parser

    add_pending_parser(asub)
    from workgraph.agents.localmodels.cli import add_models_parsers

    add_models_parsers(asub)
    from workgraph.agents.brief.cli import add_brief_parser

    add_brief_parser(asub)
    from workgraph.agents.study.cli import add_study_parser

    add_study_parser(asub)
    from workgraph.agents.career.cli import add_career_parser

    add_career_parser(asub)
    from workgraph.agents.goalsync import add_goal_parser

    add_goal_parser(asub)
    from workgraph.agents.evolve.cli import add_evolve_parser

    add_evolve_parser(asub)
    from workgraph.agents.learn.cli import add_learn_parser

    add_learn_parser(asub)
    from workgraph.agents.plan.cli import add_plan_parser

    add_plan_parser(asub)
    from workgraph.agents.precommit.cli import add_precommit_parser

    add_precommit_parser(asub)
    from workgraph.agents.bench.cli import add_bench_parser

    add_bench_parser(asub)
    from workgraph.agents.hub_search import add_search_parser

    add_search_parser(asub)

    from workgraph.agents.source_preflight import add_preflight_parser

    add_preflight_parser(asub)

    from workgraph.agents.schedule.cli import add_schedule_parser

    add_schedule_parser(asub)
    from workgraph.agents.health.cli import add_health_parser

    add_health_parser(asub)
    from workgraph.agents.handoff.cli import add_handoff_parser

    add_handoff_parser(asub)
    from workgraph.agents.adopt import add_adopt_parser

    add_adopt_parser(asub)
    from workgraph.agents.improve.cli import add_improve_parser

    add_improve_parser(asub)
    lrev = lsub.add_parser(
        "review", help="Walk pending lessons: promote, reject or skip"
    )
    lrev.add_argument(
        "--group", action="store_true", help="One decision per group of similar lessons"
    )
    skills = asub.add_parser("skills", help="Housekeeping for hub skills")
    ssub = skills.add_subparsers(dest="skills_command", required=True)
    sarch = ssub.add_parser(
        "archive", help="Move finished e2e-* skills to ~/.agents/skills-archive"
    )
    sarch.add_argument(
        "--merged",
        action="store_true",
        required=True,
        help="e2e skills whose branch is merged or whose work item is done",
    )
    sarch.add_argument("--yes", action="store_true", help="Move them (default: list)")
    sarch.add_argument("--json", action="store_true", help="Print JSON")
    spark = ssub.add_parser(
        "park",
        help="Park unused third-party skills (they cost tokens on every prompt)",
    )
    spark.add_argument("--days", type=int, default=30, help="Unused for N days (30)")
    spark.add_argument(
        "--min-age", type=int, default=7, help="Installed at least N days ago (7)"
    )
    spark.add_argument("--yes", action="store_true", help="Park them (default: list)")
    spark.add_argument("--json", action="store_true", help="Print JSON")
    sunpark = ssub.add_parser("unpark", help="Bring parked skills back")
    sunpark.add_argument("names", nargs="*", help="Skill names")
    sunpark.add_argument("--all", action="store_true", help="Every parked skill")
    sunpark.add_argument("--list", action="store_true", help="List parked skills")

    doctor = asub.add_parser(
        "doctor", help="Find what would confuse an agent (exit 1 on errors)"
    )
    doctor.add_argument("--json", action="store_true", help="Machine-readable output")
    doctor.add_argument(
        "--watch-modes",
        choices=["on", "off", "status"],
        default=None,
        help="Secret-file mode watch: on restores the mode, off only notifies",
    )
    doctor.add_argument(
        "--measure-hooks",
        action="store_true",
        help="Time every hook (throw-away HOME, short timeout) and cache it",
    )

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
    mauth = msub.add_parser(
        "auth",
        help="How remote servers authorize: OAuth metadata, PKCE, WAG (read-only)",
    )
    mauth.add_argument("names", nargs="*", help="Servers (default: all remote)")
    mauth.add_argument("--timeout", type=float, default=10.0)
    mauth.add_argument("--json", action="store_true")
    mauth.add_argument(
        "--strict", action="store_true", help="Exit 1 when any server has a fail"
    )
    madd = msub.add_parser("add", help="Add a server (validated, backed up, synced)")
    _add_server_args(madd)
    madd.add_argument("--test", action="store_true", help="Test it after adding")
    madd.add_argument("--no-sync", action="store_true")
    mrm = msub.add_parser("remove", help="Remove a server from registry and clients")
    mrm.add_argument("name")
    mrm.add_argument("--no-sync", action="store_true")
    # Agents change the registry only through `mcp stage` (B3.1). A separate
    # subcommand, not a flag, so the guard can tell the two apart exactly.
    mstage = msub.add_parser(
        "stage", help="Stage an add or remove for the developer (agents use this)"
    )
    ssub = mstage.add_subparsers(dest="stage_op", required=True)
    _add_server_args(ssub.add_parser("add", help="Stage adding a server"))
    ssub.add_parser("remove", help="Stage removing a server").add_argument("name")
    msub.add_parser("pending", help="Staged registry changes waiting for the developer")
    mapply = msub.add_parser(
        "apply-pending", help="Review and apply staged changes (developer only)"
    )
    mapply.add_argument("names", nargs="*", help="Only these servers")
    mapply.add_argument("--yes", action="store_true", help="Apply without asking")
    from workgraph.agents import mcp_install as _mcp_install

    _mcp_install.add_part2_parsers(msub, asub)
    mrun = msub.add_parser(
        "run", help="Resolve env_from secrets and exec the server (clients call this)"
    )
    mrun.add_argument("name")
    from workgraph.agents.mcp_profiles import add_profile_parser

    add_profile_parser(msub)
    mres = msub.add_parser(
        "result", help="Fetch a stored full result the proxy shaped (E15)"
    )
    mres.add_argument("id", nargs="?", help="result id from the proxy note")
    mres.add_argument("--path", default="", help="JSON path to show, e.g. items[].name")
    mres.add_argument("--offset", type=int, default=0, help="byte offset")
    mres.add_argument("--limit", type=int, default=20000, help="bytes to print")
    mres.add_argument("--list", action="store_true", help="recently stored results")
    mwrap = msub.add_parser(
        "wrap",
        help="Run any stdio server command behind the gate (for launcher scripts)",
    )
    mwrap.add_argument("--name", required=True, help="Server name for budget and audit")
    mwrap.add_argument(
        "--env", action="append", default=[], help="Environment (qa, preprod, prod ...)"
    )
    mwrap.add_argument("server_cmd", nargs=argparse.REMAINDER, help="-- command [args]")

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
        choices=list(_connection_kinds()),
    )
    cadd.add_argument("--region", default=None, help="cloudwatch-logs: AWS region")
    cadd.add_argument("--aws-profile", default=None, help="cloudwatch-logs: profile")
    cadd.add_argument("--url", default=None, help="Base URL (grafana, opensearch)")
    cadd.add_argument(
        "--host",
        action="append",
        default=[],
        help="Repeatable (not for cloudwatch-logs)",
    )
    cadd.add_argument("--port", type=int)
    cadd.add_argument("--database", default="")
    cadd.add_argument("--username", default="")
    cadd.add_argument(
        "--secret",
        action="append",
        default=[],
        help="Repeatable, tried in order: keychain:<svc>/<acct>, cmd:<p>/<ref>, "
        "env:<VAR> or envfile:<path>#<KEY>",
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
    from workgraph.agents.connection_matrix import add_connections_part2

    add_connections_part2(csub)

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


def _connection_kinds() -> tuple[str, ...]:
    from workgraph.agents.connections import KINDS

    return tuple(KINDS)


def _add_server_args(parser: argparse.ArgumentParser) -> None:
    """Arguments shared by `mcp add` and `mcp stage add`."""
    parser.add_argument("name")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--command", dest="server_command")
    target.add_argument("--url")
    parser.add_argument("--arg", action="append", default=[], help="Repeatable")
    parser.add_argument("--env", action="append", default=[], metavar="K=V")
    parser.add_argument("--header", action="append", default=[], metavar="K=V")
    parser.add_argument(
        "--env-from",
        action="append",
        default=[],
        metavar="K=REF",
        help="keychain:<service>/<account> or cmd:<provider>/<ref>",
    )
    parser.add_argument(
        "--files-from",
        action="append",
        default=[],
        metavar="K=REF",
        help="Secret file at launch: file:git:<repo>@<ref>:<path> or "
        "file:keychain:<service>/<account> (K gets the temp file's path)",
    )
    parser.add_argument("--requires", action="append", default=[], metavar="HOST:PORT")
    parser.add_argument("--network", default="", help="Name of what --requires needs")
    parser.add_argument("--environment", action="append", default=[])
    parser.add_argument("--access", choices=["read-only", "read-write"])
    parser.add_argument(
        "--enforced-by", choices=["server-flag", "credential", "label-only", "proxy"]
    )
    parser.add_argument("--clients", choices=["all", "guarded-only"])
    parser.add_argument("--note", default="")
    parser.add_argument("--skip", action="append", default=[], metavar="CLIENT")
    parser.add_argument("--replace", action="store_true")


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

            return worklog.cmd_work(args, paths)
        if command == "components":
            from workgraph.agents import components

            return components.cmd(args, paths)
        if command == "feedback":
            from workgraph.agents import feedback

            return feedback.cmd(args, paths)
        if command == "backup":
            from workgraph.agents import backup

            return backup.cmd_backup(args, paths)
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
    import datetime as _dt

    with contextlib.suppress(OSError):  # `health status` shows the hub checks

        from workgraph.agents.health import providers as _hp

        _hp.save_doctor(paths, findings, _dt.datetime.now())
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

    from workgraph.agents import mcp_admin, mcp_probe, mcp_stage
    from workgraph.agents.mcp_clients import load_registry

    sub = args.mcp_command
    if sub == "run":
        return mcp_admin.run_server(paths, args.name)
    if sub == "wrap":
        from workgraph.agents import mcp_wrap

        return mcp_wrap.cmd_wrap(args, paths)
    if sub == "profile":
        from workgraph.agents import mcp_profiles

        return mcp_profiles.cmd_profile(args, paths)
    if sub == "result":
        from workgraph.agents import result_shaping

        return result_shaping.cmd_result(args, paths)
    if sub == "auth":
        from workgraph.agents import mcp_auth

        return mcp_auth.cmd_auth(args, paths)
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
            for line in mcp_probe.describe_tool_changes(res):
                print(f"            {line}")
            if res.status == mcp_probe.FAILED:
                from workgraph.agents.secret_store import check_env_from

                entry = load_registry(paths).servers.get(res.name) or {}
                for var, state in check_env_from(entry.get("env_from") or {}).items():
                    if state != "present":
                        print(f"            secret {var}: {state}")
            bad += res.status == mcp_probe.FAILED
        print(f"results saved to {paths.display(mcp_probe.health_path(paths))}")
        if bad:
            from workgraph import featurelog

            # a server that fails its test is the test's finding (a missing
            # token, a host behind VPN), shown by the mcp doctor check; the
            # test command itself worked
            featurelog.verdict(f"agents mcp test: {bad} server(s) failed")
        return 1 if bad else 0
    staging = sub == "stage"
    if staging:
        sub = args.stage_op
        args.test, args.no_sync = False, True
    if sub == "pending":
        staged = mcp_stage.list_staged(paths)
        if not staged:
            print("no staged changes")
        for rec in staged:
            print(f"{rec['op']:6} {rec['name']:28} staged {rec.get('staged_at', '')} "
                  f"by {rec.get('staged_by', '?')}")  # fmt: skip
        return 0
    if sub == "apply-pending":

        def confirm(rec: dict[str, object], lines: list[str]) -> bool:
            print(f"\n{rec['op']} {rec['name']} (staged by {rec.get('staged_by')})")
            print("\n".join(lines) or "(no difference)")
            return bool(args.yes) or (_ask("apply? [y/N] ") or "").strip().lower() in (
                "y",
                "yes",
            )

        done = mcp_stage.apply_pending(
            SyncContext(paths), args.names or None, confirm=confirm
        )
        print(f"applied: {', '.join(done) or 'nothing'}")
        if done:
            _print_sync(paths)
        return 0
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
        if args.files_from:
            new_entry["files_from"] = _pairs(args.files_from, "--files-from")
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
        if staging:
            staged_file = mcp_stage.stage(
                paths, "add", args.name, new_entry, replace=args.replace
            )
            print(f"staged {args.name} in {paths.display(staged_file)}; the developer "
                  f"applies it with: {mcp_stage.APPLY_COMMAND}")  # fmt: skip
            return 0
        mcp_admin.add_server(ctx, args.name, new_entry, replace=args.replace)
        print(f"added {args.name} to {paths.display(paths.registry)}")
    elif staging:
        staged_file = mcp_stage.stage(paths, "remove", args.name)
        print(f"staged removal of {args.name} in {paths.display(staged_file)}; the "
              f"developer applies it with: {mcp_stage.APPLY_COMMAND}")  # fmt: skip
        return 0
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
    from workgraph.agents.connection_matrix import dispatch_connections_part2

    handled = dispatch_connections_part2(args, paths)
    if handled is not None:
        return handled
    conns = cx.load_connections(paths)
    if sub == "list":
        if not conns:
            print("no connections (add one with `workgraph agents connections add`)")
        for name, c in sorted(conns.items()):
            env = "/".join(c.get("environments", [])) or "-"
            n_src = len(c.get("secrets") or ([c["secret"]] if c.get("secret") else []))
            held = f"{n_src} credential source(s)" if n_src else "no secret"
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
        # One value keeps the old 'secret' field (and its error); env:/envfile:
        # sources and several values go to the ordered 'secrets' list.
        one_ref = len(args.secret) == 1 and not args.secret[0].startswith(
            ("env:", "envfile:")
        )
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
            ("secret", args.secret[0] if one_ref else None),
            ("secrets", args.secret if args.secret and not one_ref else None),
            ("region", args.region),
            ("aws_profile", args.aws_profile),
            ("url", args.url),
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
