# SPDX-License-Identifier: Apache-2.0
"""The argparse tree of `workgraph agents`

Split out of :mod:`workgraph.agents.cli` (ADR-0105): it reads that module's
names at call time (``_base.X``), so a patch of ``cli.X`` reaches this code
too."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any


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

    from workgraph.agents import backup_cli as _backup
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
    _base()._add_server_args(madd)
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
    _base()._add_server_args(ssub.add_parser("add", help="Stage adding a server"))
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
        choices=list(_base()._connection_kinds()),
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


def _base() -> Any:
    from workgraph.agents import cli as base

    return base
