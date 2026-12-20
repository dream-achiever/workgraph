# SPDX-License-Identifier: Apache-2.0
"""CLI entrypoint for workgraph."""

from __future__ import annotations

import argparse
import contextlib
import os
import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from workgraph import __version__
from workgraph import report as _report
from workgraph import state as _state
from workgraph.config import AppConfig
from workgraph.daemon import (
    LAUNCH_AGENT_LABEL,
    REINDEX_LOG_FILENAME,
    UPDATE_LAUNCH_AGENT_LABEL,
    DaemonState,
    DaemonStatus,
    ReindexResult,
    check_and_apply_self_update,
    install_launch_agent,
    install_update_checker_launch_agent,
    launch_agent_installed,
    load_daemon_cli_config,
    probe_status,
    provision_daemon_config,
    reindex_pid_path,
    reindex_repos,
    resolve_self_update_source,
    running_reindex_pid,
    spawn_background_reindex,
    start_daemon,
    stop_daemon,
    uninstall_daemon,
    uninstall_launch_agent,
    update_external_tools,
)
from workgraph.db import Database, JobStore, Migrator
from workgraph.discovery import (
    EnvironmentStore,
    RepoGroupStore,
    RepoStatus,
    RepoStore,
    accept_environment_suggestion,
    accept_suggestion,
    find_environment_suggestion,
    find_suggestion,
    repo_key_for_path,
    suggest_environments,
    suggest_groups,
)
from workgraph.doctor import DoctorReport, SurfaceReport, inspect_data_dir, run_doctor
from workgraph.framework import resolve_data_dir
from workgraph.graph.models import CrossRepoEdge
from workgraph.instance import InstanceConflictError, read_lock_pid
from workgraph.log import configure_logging
from workgraph.platform import get_platform
from workgraph.plugins.resolve import ToolNotFoundError
from workgraph.state import write_text_atomic
from workgraph.stats import ToolCallLogStore
from workgraph.watch import load_watch_config, prepare_watch_app

# Verbs shared by the nested `workgraph daemon <verb>` form and the top-level
# `workgraph <verb>` convenience aliases. One definition so the two surfaces
# cannot drift on flags the way R17/R23 warned about for resolution logic.
_DAEMON_VERBS: tuple[tuple[str, str], ...] = (
    ("install", "Write LaunchAgent plist only (does not start)"),
    (
        "uninstall",
        "Unload LaunchAgent and remove all daemon state (data/logs/runtime)",
    ),
    ("start", "Bootstrap/start LaunchAgent (requires install)"),
    ("stop", "Bootout LaunchAgent so KeepAlive cannot restart it"),
    ("restart", "Stop (idempotent) then start the LaunchAgent"),
    ("status", "Report not_running / running / stale (+ installed/loaded)"),
)


def _add_daemon_verb_args(p: argparse.ArgumentParser, name: str) -> None:
    """Wire one daemon verb's flags identically wherever it is mounted."""
    p.add_argument(
        "--config",
        type=Path,
        default=None,
        help=(
            "Path to TOML config (default for daemon commands: "
            "platform data_dir/config.toml — not cwd .workgraph.toml)"
        ),
    )
    if name == "install":
        p.add_argument(
            "--load",
            action="store_true",
            help="Also bootstrap into launchd after writing the plist",
        )
        p.add_argument(
            "--no-load",
            action="store_true",
            help=argparse.SUPPRESS,  # historical default; install never loads now
        )
    if name == "uninstall":
        p.add_argument(
            "--no-load",
            action="store_true",
            help="Skip launchctl bootout (still removes plist and state dirs)",
        )
        p.add_argument(
            "--confirm",
            action="store_true",
            help=(
                "Required when the target data_dir has real repo_groups/"
                "cross_repo_edges — uninstall never deletes accumulated "
                "cross-repo state silently"
            ),
        )
        p.add_argument(
            "--no-backup",
            action="store_true",
            help=(
                "With --confirm: do not copy the database to "
                "<data_dir>-uninstall-backup-<timestamp>/ before deleting it"
            ),
        )


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser."""
    parser = argparse.ArgumentParser(
        prog="workgraph",
        description=(
            "Local-first workspace intelligence orchestrator "
            "(discover, sync, cross-repo graph, MCP context)"
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("version", help="Print the workgraph version and exit")

    watch = sub.add_parser(
        "watch",
        help="Foreground/watch loop: discover, watch git state, sync plugins",
    )
    watch.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )
    watch.add_argument(
        "--once",
        action="store_true",
        help="Discover and sync all repos once, then exit (smoke test)",
    )
    watch.add_argument(
        "--log-level",
        default=None,
        help="Override logging.level (e.g. INFO, DEBUG)",
    )
    watch.add_argument(
        "--background",
        action="store_true",
        help=(
            "Also write structured JSON logs to a file under the platform "
            "log dir (ADR-0010). Set automatically by `workgraph daemon "
            "install`'s LaunchAgent; not needed for an ad-hoc foreground run."
        ),
    )

    daemon = sub.add_parser(
        "daemon",
        help="macOS LaunchAgent lifecycle (install/start/stop/restart/status)",
    )
    daemon_sub = daemon.add_subparsers(dest="daemon_command", required=True)

    for name, help_text in _DAEMON_VERBS:
        p = daemon_sub.add_parser(name, help=help_text)
        _add_daemon_verb_args(p, name)

    # Top-level convenience aliases: `workgraph install` == `workgraph daemon
    # install`, etc. Same underlying dispatch functions (see main()) — no
    # behavior duplicated, just a shorter surface matching product language.
    for name, help_text in _DAEMON_VERBS:
        p = sub.add_parser(name, help=f"{help_text} (same as `daemon {name}`)")
        _add_daemon_verb_args(p, name)

    repos = sub.add_parser("repos", help="Repository registry and groups")
    repos_sub = repos.add_subparsers(dest="repos_command", required=True)
    health = repos_sub.add_parser(
        "health",
        help="Per repo: index state, freshness, graph size, failures, coverage gaps",
    )
    health.add_argument(
        "paths", nargs="*", type=Path, help="Repos (default: every active repo)"
    )
    health.add_argument("--json", action="store_true")
    health.add_argument(
        "--fast", action="store_true", help="Skip the freshness probe (no git calls)"
    )
    health.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: platform daemon data_dir/config.toml)",
    )
    group = repos_sub.add_parser("group", help="Manage repo groups (Phase 1)")
    group_sub = group.add_subparsers(dest="group_command", required=True)

    create = group_sub.add_parser("create", help="Create an empty named group")
    create.add_argument("name", help="Unique group name")
    create.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    add = group_sub.add_parser("add", help="Add repo path(s) to a group")
    add.add_argument("name", help="Group name")
    add.add_argument(
        "paths",
        nargs="+",
        type=Path,
        help="One or more repository paths",
    )
    add.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    list_p = group_sub.add_parser("list", help="List groups and members")
    list_p.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    suggest = group_sub.add_parser(
        "suggest",
        help="Suggest groups (parent dir / remote namespace); never writes",
    )
    suggest.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    accept = group_sub.add_parser(
        "accept",
        help="Create a group from a suggestion (requires --confirm)",
    )
    accept.add_argument(
        "suggestion",
        help="Suggestion id (kind:label) or label from ``group suggest``",
    )
    accept.add_argument(
        "--confirm",
        action="store_true",
        help="Required: write the suggested group (refuses without this flag)",
    )
    accept.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    environment = repos_sub.add_parser(
        "environment",
        help="Manage cross-repo environment pairings (Phase 8B, ADR-0032)",
    )
    environment_sub = environment.add_subparsers(
        dest="environment_command", required=True
    )

    env_suggest = environment_sub.add_parser(
        "suggest",
        help=(
            "Suggest environments (different-origin repos on same-suffixed "
            "branches); never writes"
        ),
    )
    env_suggest.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    env_add = environment_sub.add_parser(
        "add",
        help="Create an environment from a suggestion (requires --confirm)",
    )
    env_add.add_argument(
        "suggestion",
        help="Suggestion id (kind:label) or label from ``environment suggest``",
    )
    env_add.add_argument(
        "--confirm",
        action="store_true",
        help="Required: write the suggested environment (refuses without this flag)",
    )
    env_add.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    env_expect = environment_sub.add_parser(
        "expect",
        help="Record the tag (or ref) a member's checkout should be at",
    )
    env_expect.add_argument("environment", help="Environment name")
    env_expect.add_argument("repo", type=Path, help="Member checkout path")
    expect_what = env_expect.add_mutually_exclusive_group(required=True)
    expect_what.add_argument("--tag", default=None, help="Expected tag")
    expect_what.add_argument(
        "--ref", default=None, help="Expected branch, tag or commit"
    )
    expect_what.add_argument(
        "--clear", action="store_true", help="Forget the expectation"
    )
    env_expect.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    env_status = environment_sub.add_parser(
        "status",
        help="Each member: branch and expected tag vs its checkout (local git only)",
    )
    env_status.add_argument("environment", nargs="?", default=None)
    env_status.add_argument("--json", action="store_true")
    env_status.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    mcp_p = sub.add_parser(
        "mcp",
        help="Run MCP server (context + blast/coupled + affected-tests, stdio)",
    )
    mcp_p.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: WORKGRAPH_CONFIG or ./.workgraph.toml)",
    )

    from workgraph.agents.cli import add_agents_parser

    add_agents_parser(sub)

    mcp_init = sub.add_parser(
        "mcp-init",
        help=(
            "Print (or --write) a ready-to-paste mcp.json 'workgraph' entry, "
            "with the real installed command resolved for you (Investigation 025)"
        ),
    )
    mcp_init.add_argument(
        "--config",
        type=Path,
        default=None,
        help=(
            "Absolute/relative config path to bake into the entry as "
            "--config and WORKGRAPH_CONFIG (explicit input only — not "
            "discovered; omit for the dynamic cwd-.workgraph.toml shape)"
        ),
    )
    mcp_init.add_argument(
        "--group",
        default=None,
        help="Repo group name to bake into the entry as WORKGRAPH_GROUP",
    )
    mcp_init.add_argument(
        "--write",
        type=Path,
        default=None,
        help=(
            "Merge the entry into this mcp.json's mcpServers (default: "
            "print the JSON snippet to stdout only, write nothing)"
        ),
    )

    graph = sub.add_parser("graph", help="Cross-repo graph (Phase 2+)")
    graph_sub = graph.add_subparsers(dest="graph_command", required=True)
    deps = graph_sub.add_parser(
        "deps",
        help=(
            "Show cross-repo edges for a group "
            "(shared_dependency, config_reference, contract_match, change_coupling)"
        ),
    )
    deps.add_argument(
        "--group",
        default=None,
        help="Repo group name (default: sole group, else required)",
    )
    deps.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON instead of text",
    )
    deps.add_argument(
        "--refresh",
        action="store_true",
        help="Force re-correlate even if edges look fresh",
    )
    deps.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    coupling = graph_sub.add_parser(
        "coupling",
        help="Show change_coupling edges for a group (Phase 4)",
    )
    coupling.add_argument(
        "--group",
        default=None,
        help="Repo group name (default: sole group, else required)",
    )
    coupling.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON instead of text",
    )
    coupling.add_argument(
        "--refresh",
        action="store_true",
        help="Force re-correlate even if edges look fresh",
    )
    coupling.add_argument(
        "--window",
        default=None,
        help="Lookback window (e.g. 180d); default Decision 025 = 180d",
    )
    coupling.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    blast = graph_sub.add_parser(
        "blast-radius",
        help=(
            "In-repo CodeGraph impact + cross_repo_edges hops "
            "(Phase 5b); TARGET is repo:symbol"
        ),
    )
    blast.add_argument(
        "target",
        help="repo:symbol (repo = group member name or path)",
    )
    blast.add_argument(
        "--role",
        choices=["developer", "release", "deployed"],
        default=None,
        help="Only checkouts with this role (worktree role/pin, ADR-0052)",
    )
    blast.add_argument(
        "--group",
        default=None,
        help="Repo group name (default: sole group, else required)",
    )
    blast.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON instead of text",
    )
    blast.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )

    doctor = sub.add_parser(
        "doctor",
        help=(
            "Diagnose multi-surface data_dir split-brain (R17): resolve "
            "cli/daemon/mcp data_dir independently and flag disagreement"
        ),
    )
    doctor.add_argument(
        "--config",
        type=Path,
        default=None,
        help=(
            "Explicit config path applied to every surface's own resolution "
            "(default: let each surface resolve independently, the way real "
            "invocations do — this is what actually catches split-brain)"
        ),
    )
    doctor.add_argument(
        "--no-daemon-status",
        action="store_true",
        help="Skip probing LaunchAgent reachability (data_dir DB health only)",
    )

    setup = sub.add_parser(
        "setup",
        help=(
            "One-shot: provision config + install + start the LaunchAgent "
            "(macOS only), so every git repo under $HOME is discovered and "
            "kept in sync (CodeGraph + Graphify) automatically — zero "
            "further manual steps. Safe to re-run."
        ),
    )
    setup.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: platform data_dir/config.toml)",
    )

    update = sub.add_parser(
        "update",
        help=(
            "Re-run `uv tool install --force` against the workgraph repo and, "
            "if the installed version actually changed, restart the watch "
            "LaunchAgent so it takes effect (macOS only for the restart step; "
            "the install check itself is not platform-gated). Also runs "
            "`codegraph upgrade` + `uv tool upgrade graphifyy` (ADR-0039). "
            "`workgraph setup` provisions a second LaunchAgent that runs this "
            "automatically every 24h (ADR-0038) — this subcommand is the "
            "same check, run on demand."
        ),
    )
    update.add_argument(
        "--config",
        type=Path,
        default=None,
        help=(
            "Path to TOML config (default: platform daemon data_dir/"
            "config.toml) — read only for a persisted self_update_source "
            "override (ADR-0040), else the public default is used"
        ),
    )
    update.add_argument(
        "--force-reindex",
        action="store_true",
        help=(
            "Rebuild every discovered repo's existing codegraph/graphify "
            "index even when neither tool's version changed (ADR-0041). "
            "Without this flag a rebuild only follows a real version change."
        ),
    )
    update.add_argument(
        "--foreground",
        action="store_true",
        help=(
            "Run the reindex in this process and wait for it, instead of "
            "starting it in the background (the default)."
        ),
    )

    reindex = sub.add_parser(
        "reindex",
        help=(
            "Force-rebuild the existing codegraph/graphify index of every "
            "active discovered repo (ADR-0041). `workgraph update` starts "
            "this in the background after a tool version change."
        ),
    )
    reindex.add_argument(
        "--tools",
        nargs="+",
        choices=["codegraph", "graphify"],
        default=["codegraph", "graphify"],
        help="Which indexes to rebuild (default: both)",
    )
    reindex.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: platform daemon data_dir/config.toml)",
    )

    stats = sub.add_parser(
        "stats",
        help=(
            "Local-only tool-call log maintenance (ADR-0033). No reporting "
            "yet (Phase B, deferred) — this is --purge only for now."
        ),
    )
    stats.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.workgraph.toml if present)",
    )
    stats.add_argument(
        "--purge",
        action="store_true",
        help="Delete all logged tool_call_log rows and exit",
    )
    stats.add_argument(
        "--purge-resolved-jobs",
        action="store_true",
        help=(
            "Delete superseded terminal jobs rows (succeeded/failed/"
            "cancelled behind a newer row for the same repo) and exit"
        ),
    )

    wt = sub.add_parser(
        "worktree", help="Checkout roles and worktrees pinned to a ref (ADR-0052)"
    )
    wt_sub = wt.add_subparsers(dest="worktree_command", required=True)
    wpin = wt_sub.add_parser(
        "pin", help="Create or move a detached worktree at a ref and record it"
    )
    wpin.add_argument(
        "repo", type=Path, nargs="?", help="The repo (any checkout of it)"
    )
    wpin.add_argument(
        "name",
        nargs="?",
        help="Short name, e.g. prod-de; default path <repo>-<name> "
        "(with --from: default is the role, e.g. <repo>-deployed)",
    )
    wpin.add_argument("--ref", default=None, help="Tag, branch or commit")
    wpin.add_argument(
        "--from",
        dest="from_file",
        type=Path,
        default=None,
        help="Pin many: a file of 'repo ref evidence...' lines (# comments and "
        "blank lines ignored); '-' reads stdin. Never queries CI or deploy systems",
    )
    wpin.add_argument("--path", type=Path, default=None)
    wpin.add_argument("--role", choices=["deployed", "release"], default="deployed")
    wpin.add_argument("--evidence", default=None, help="Why this ref (cite a source)")
    wpin.add_argument(
        "--fetch",
        action="store_true",
        help="git fetch --tags origin if the ref is unknown",
    )
    wpin.add_argument(
        "--check-newer",
        action="store_true",
        help="List tags newer than each pin in its tag series (candidates only; "
        "git fetch --tags first). REPO, if given, filters the pins",
    )
    wpin.add_argument(
        "--proof-command",
        default=None,
        help="Your command that prints JSON {tag, commit, proven, evidence}; "
        "{repo} {name} {path} {ref} {tag} are filled in ({tag}: once per candidate)",
    )
    wpin.add_argument(
        "--incident", default=None, help="List recovery candidates newer than TAG"
    )
    wpin.add_argument(
        "--apply",
        action="store_true",
        help="With --check-newer: move each pin to its newest proven tag "
        "(detached, clean checkouts only)",
    )
    wpin.add_argument(
        "--no-fetch", action="store_true", help="With --check-newer: local tags only"
    )
    wpin.add_argument(
        "--work-item",
        action="store_true",
        help="With --check-newer: open one work item per pin with new drift",
    )
    wpin.add_argument("--json", action="store_true")
    wlist = wt_sub.add_parser(
        "list", help="Checkouts with a role, drift and index state"
    )
    wlist.add_argument("--repo", default=None)
    wlist.add_argument("--role", choices=["developer", "release", "deployed"])
    wlist.add_argument("--json", action="store_true")
    wrole = wt_sub.add_parser("role", help="Set a checkout's role (no git changes)")
    wrole.add_argument("path", type=Path)
    wrole.add_argument("role", choices=["developer", "release", "deployed"])
    for wp in (wpin, wlist, wrole):
        wp.add_argument(
            "--config",
            type=Path,
            default=None,
            help="Path to TOML config (default: platform daemon data_dir/config.toml)",
        )

    pre = sub.add_parser(
        "preflight",
        help="Before a commit: secrets in the diff, tracked build outputs (read-only)",
    )
    pre.add_argument("--staged", action="store_true", help="Check the staged diff")
    pre.add_argument("--repo", type=Path, default=Path("."))
    pre.add_argument(
        "--history",
        action="store_true",
        help="Scan pushed history (remote-tracking refs) for secrets; opens a "
        "rotation todo per finding. Never rewrites history",
    )
    pre.add_argument("--since", default=None, help="With --history: commits after REF")
    pre.add_argument(
        "--no-todo", action="store_true", help="With --history: report only"
    )
    pre.add_argument("--json", action="store_true")

    from workgraph.runconfigs import add_runconfigs_parser

    add_runconfigs_parser(sub)

    gi = sub.add_parser(
        "graphify-ignore", help="Suggest .graphifyignore lines for data/binary files"
    )
    gi_sub = gi.add_subparsers(dest="gi_command", required=True)
    gis = gi_sub.add_parser("suggest", help="Print suggestions (append with --write)")
    gis.add_argument("repo", type=Path)
    gis.add_argument("--write", action="store_true", help="Append them to the file")

    jobs = sub.add_parser(
        "jobs",
        help="Failed jobs: list grouped by repo and cause, retry or clear them",
    )
    jobs_sub = jobs.add_subparsers(dest="jobs_command", required=True)
    for verb, verb_help in (
        ("list", "Failed jobs grouped by repo, kind and cause"),
        ("retry", "Re-queue the newest failed job of each repo now"),
        ("clear", "Delete failed jobs (dry run unless --yes)"),
    ):
        jp = jobs_sub.add_parser(verb, help=verb_help)
        jp.add_argument(
            "--repo",
            default=None,
            help="Only this repo: an absolute path or a repo folder name",
        )
        jp.add_argument(
            "--config",
            type=Path,
            default=None,
            help="Path to TOML config (default: platform daemon data_dir/config.toml)",
        )
        if verb == "clear":
            jp.add_argument(
                "--older-than",
                type=float,
                default=None,
                metavar="DAYS",
                help="Only failures last updated more than DAYS days ago",
            )
            jp.add_argument(
                "--yes", action="store_true", help="Delete; without it, only count"
            )

    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI. Returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    from workgraph import featurelog

    # every command is a feature in the feature log (ADR-0098)
    words = sys.argv[1:] if argv is None else argv
    with featurelog.command(parser, words) as span:
        try:
            return span.exit(_dispatch(args))
        except BrokenPipeError:
            if not _stdout_reader_gone():
                raise  # a pipe to a subprocess or socket: a real failure
            return span.exit(0)  # `workgraph ... | head`: the reader had enough


def _stdout_reader_gone() -> bool:
    """True when stdout's reader has closed the pipe; stdout then points at
    /dev/null so the exit flush does not fail again (exit 120)."""
    try:
        sys.stdout.flush()
        return False
    except BrokenPipeError:
        with contextlib.suppress(OSError, ValueError):
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            os.close(devnull)
        return True
    except (OSError, ValueError):
        return False


def _dispatch(args: argparse.Namespace) -> int:
    if args.command is None or args.command == "version":
        print(__version__)
        return 0

    if args.command == "watch":
        return _cmd_watch(args)

    if args.command == "daemon":
        return _cmd_daemon(args)

    if args.command in _DAEMON_DISPATCH:
        # Top-level convenience alias for `daemon <verb>` — same function,
        # same exception handling, proven identical by test_watch_cli.py.
        return _run_daemon_cmd(_DAEMON_DISPATCH[args.command], args)

    if args.command == "repos":
        return _cmd_repos(args)

    if args.command == "mcp":
        return _cmd_mcp(args)

    if args.command == "mcp-init":
        return _cmd_mcp_init(args)

    if args.command == "agents":
        from workgraph.agents.cli import cmd_agents

        return cmd_agents(args)

    if args.command == "graph":
        return _cmd_graph(args)

    if args.command == "doctor":
        return _cmd_doctor(args)

    if args.command == "stats":
        return _cmd_stats(args)

    if args.command == "jobs":
        return _cmd_jobs(args)

    if args.command == "graphify-ignore":
        return _cmd_graphify_ignore(args)

    if args.command == "worktree":
        return _cmd_worktree(args)

    if args.command == "preflight":
        return _cmd_preflight(args)

    if args.command == "runconfigs":
        from workgraph.runconfigs import cmd_runconfigs

        return cmd_runconfigs(args)

    if args.command == "setup":
        return _cmd_setup(args)

    if args.command == "update":
        return _cmd_update(args)

    if args.command == "reindex":
        return _cmd_reindex(args)

    print(f"unknown command: {args.command}", file=sys.stderr)
    return 2


def _cmd_mcp(args: argparse.Namespace) -> int:
    from workgraph.mcp.server import run_stdio

    run_stdio(config_path=args.config)
    return 0


def _cmd_mcp_init(args: argparse.Namespace) -> int:
    import json

    from workgraph.mcp_init import (
        generate_workgraph_entry,
        merge_workgraph_entry_into_mcp_json,
    )

    entry = generate_workgraph_entry(config=args.config, group=args.group)
    snippet = json.dumps({"workgraph": entry}, indent=2)

    if args.write is None:
        print(snippet)
        return 0

    result = merge_workgraph_entry_into_mcp_json(args.write, entry)
    if not result.written:
        print(f"not written: {result.reason}", file=sys.stderr)
        print(snippet)
        return 1
    print(f"wrote {args.write}")
    return 0


def _cmd_graph(args: argparse.Namespace) -> int:
    if args.graph_command == "blast-radius":
        return _cmd_blast_radius(args)
    if args.graph_command not in {"deps", "coupling"}:
        print(f"unknown graph command: {args.graph_command}", file=sys.stderr)
        return 2
    from workgraph.graph import (
        EDGE_TYPE_CHANGE_COUPLING,
        EDGE_TYPE_CONFIG_REFERENCE,
        EDGE_TYPE_CONTRACT_MATCH,
        EDGE_TYPE_SHARED_DEPENDENCY,
        CrossRepoEdgeStore,
        DatasourceStore,
        correlate_group,
    )
    from workgraph.graph.staleness import group_edges_stale

    coupling_only = args.graph_command == "coupling"
    window = getattr(args, "window", None)

    try:
        db, groups, _repos = _open_group_store(args.config)
        edges = CrossRepoEdgeStore(db)
        datasources = DatasourceStore(db)
        try:
            name = args.group
            if name is None:
                all_groups = groups.list_groups()
                if len(all_groups) == 1:
                    name = all_groups[0].name
                elif not all_groups:
                    print("no repo groups; create one first", file=sys.stderr)
                    return 1
                else:
                    print(
                        "multiple groups; pass --group <name>",
                        file=sys.stderr,
                    )
                    return 1
            group = groups.get_by_name(name)
            if group is None:
                print(f"unknown group: {name}", file=sys.stderr)
                return 1
            need = (
                args.refresh
                or edges.count_for_group(group.id) == 0
                or group_edges_stale(groups, edges, group.name)
                or (coupling_only and window is not None)
            )
            summary: dict[str, object] | None = None
            if need:
                summary = correlate_group(
                    groups,
                    edges,
                    group.name,
                    coupling_window=window,
                    datasources=datasources,
                )
            rows = edges.list_for_group(group.id)
            if coupling_only:
                rows = [e for e in rows if e.edge_type == EDGE_TYPE_CHANGE_COUPLING]
            if args.json:
                import json

                payload = {
                    "group": group.name,
                    "group_id": group.id,
                    "refreshed": bool(need),
                    "summary": summary,
                    "edges": [
                        {
                            "edge_type": e.edge_type,
                            "src_repo_key": e.src_repo_key,
                            "src_ref": e.src_ref,
                            "dst_repo_key": e.dst_repo_key,
                            "dst_ref": e.dst_ref,
                            "confidence": e.confidence,
                            "evidence": e.evidence,
                            "computed_at": e.computed_at,
                        }
                        for e in rows
                    ],
                }
                if summary is None:
                    from workgraph.discovery.groups import same_origin_suppression_note

                    members = groups.list_members(group.name)
                    note = same_origin_suppression_note(
                        [Path(m.repo_key) for m in members]
                    )
                    if note:
                        payload["same_origin_note"] = note
                print(json.dumps(payload, indent=2))
                return 0
            print(f"group={group.name}\tedges={len(rows)}")
            if summary is not None:
                note_raw = summary.get("same_origin_note")
                if isinstance(note_raw, str) and note_raw:
                    print(f"note: {note_raw}")
                errs = summary.get("errors")
                if isinstance(errs, list):
                    for err in errs:
                        print(f"warning: {err}", file=sys.stderr)
            else:
                from workgraph.discovery.groups import same_origin_suppression_note

                members = groups.list_members(group.name)
                note = same_origin_suppression_note([Path(m.repo_key) for m in members])
                if note:
                    print(f"note: {note}")
            if coupling_only:
                print(f"## change_coupling ({len(rows)})")
                _print_edges_by_pair(rows)
                return 0
            shared = [e for e in rows if e.edge_type == EDGE_TYPE_SHARED_DEPENDENCY]
            refs = [e for e in rows if e.edge_type == EDGE_TYPE_CONFIG_REFERENCE]
            contracts = [e for e in rows if e.edge_type == EDGE_TYPE_CONTRACT_MATCH]
            coupling = [e for e in rows if e.edge_type == EDGE_TYPE_CHANGE_COUPLING]
            print(f"## shared_dependency ({len(shared)})")
            _print_edges_by_pair(shared)
            print(f"## config_reference ({len(refs)})")
            _print_edges_by_pair(refs)
            print(f"## contract_match ({len(contracts)})")
            _print_edges_by_pair(contracts)
            print(f"## change_coupling ({len(coupling)})")
            _print_edges_by_pair(coupling)
            return 0
        finally:
            db.close()
    except (KeyError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _cmd_blast_radius(args: argparse.Namespace) -> int:
    from workgraph.graph.blast_radius import (
        BlastRadiusRequest,
        blast_radius_json,
        build_blast_radius,
    )
    from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore

    target = str(args.target)
    if ":" not in target:
        print("TARGET must be repo:symbol", file=sys.stderr)
        return 2
    repo, symbol = target.split(":", 1)
    repo, symbol = repo.strip(), symbol.strip()
    if not repo or not symbol:
        print("TARGET must be repo:symbol", file=sys.stderr)
        return 2
    try:
        db, groups, _repos = _open_group_store(args.config)
        edges = CrossRepoEdgeStore(db)
        datasources = DatasourceStore(db)
        environments = EnvironmentStore(db)
        try:
            name = args.group
            if name is None:
                all_groups = groups.list_groups()
                if len(all_groups) == 1:
                    name = all_groups[0].name
                elif not all_groups:
                    print("no repo groups; create one first", file=sys.stderr)
                    return 1
                else:
                    print(
                        "multiple groups; pass --group <name>",
                        file=sys.stderr,
                    )
                    return 1
            req = BlastRadiusRequest(
                repo=repo, symbol=symbol, group_name=name, role=args.role
            )
            if args.json:
                import json

                print(
                    json.dumps(
                        blast_radius_json(
                            req,
                            groups=groups,
                            edges_store=edges,
                            datasource_store=datasources,
                            environment_store=environments,
                        ),
                        indent=2,
                    )
                )
            else:
                print(
                    build_blast_radius(
                        req,
                        groups=groups,
                        edges_store=edges,
                        datasource_store=datasources,
                        environment_store=environments,
                    )
                )
            return 0
        finally:
            db.close()
    except (KeyError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _print_edges_by_pair(rows: list[CrossRepoEdge]) -> None:
    from pathlib import Path

    by_pair: dict[tuple[str, str], list[CrossRepoEdge]] = {}
    for e in rows:
        src = Path(e.src_repo_key).name
        dst = Path(e.dst_repo_key).name
        by_pair.setdefault((src, dst), []).append(e)
    if not by_pair:
        print("(none)")
        return
    for (src, dst), items in sorted(by_pair.items()):
        print(f"{src} -> {dst}")
        for e in items:
            print(f"  {e.src_ref}  =>  {e.dst_ref}")


def _open_group_store(
    config_path: Path | None,
) -> tuple[Database, RepoGroupStore, RepoStore]:
    config = load_watch_config(config_path)
    data_dir = resolve_data_dir(config, get_platform())
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    return db, RepoGroupStore(db), RepoStore(db)


def _cmd_repos_health(args: argparse.Namespace) -> int:
    """``workgraph repos health`` (ADR-0051). Read-only."""
    import json as _json

    from workgraph.discovery.models import RepoStatus
    from workgraph.discovery.store import RepoStore
    from workgraph.index_health import missing_extractors, repo_health
    from workgraph.jobs.failures import load_failure_groups

    config, _config_path = load_daemon_cli_config(args.config, platform=get_platform())
    db_path = resolve_data_dir(config, get_platform()) / "workgraph.sqlite3"
    failures: dict[str, str] = {}
    paths: list[Path] = [p.expanduser().resolve() for p in args.paths]
    if db_path.is_file():
        db = Database(db_path)
        try:
            if not paths:
                paths = [
                    r.path for r in RepoStore(db).list_repos(status=RepoStatus.ACTIVE)
                ]
            for group in load_failure_groups(db):
                if group.repo_path and group.repo_path not in failures:
                    failures[group.repo_path] = f"{group.cause} ({group.count}x)"
        finally:
            db.close()
    if not paths:
        print("no repos: pass paths, or let the daemon discover some first")
        return 0
    missing = missing_extractors()
    rows = [
        repo_health(
            p,
            missing=missing,
            last_failure=failures.get(str(p), ""),
            probe=not args.fast,
        )
        for p in paths
        if p.is_dir()
    ]
    if args.json:
        print(
            _json.dumps(
                [
                    {
                        "path": str(r.path),
                        "codegraph": r.codegraph,
                        "stale": r.stale,
                        "freshness": r.freshness,
                        "graph_nodes": r.graph_nodes,
                        "graph_bytes": r.graph_bytes,
                        "last_failure": r.last_failure,
                        "problems": r.problems,
                        "notes": r.notes,
                    }
                    for r in rows
                ],
                indent=2,
            )
        )
        return 0
    healthy = 0
    noted = 0
    for r in rows:
        healthy += not r.problems
        noted += bool(r.notes)
        if not r.problems:
            continue
        print(f"{r.path}")
        for problem in r.problems:
            print(f"  - {problem}")
        for note in r.notes:
            print(f"  note: {note}")
    print(f"{healthy}/{len(rows)} repo(s) healthy")
    if noted:
        print(f"{noted} repo(s) with notes (see --json)")
    return 0


def _cmd_worktree(args: argparse.Namespace) -> int:
    """``workgraph worktree pin|list|role`` (ADR-0052)."""
    import json as _json

    from workgraph.checkouts import CheckoutStore, describe, pin_worktree

    config, _config_path = load_daemon_cli_config(args.config, platform=get_platform())
    db = Database(resolve_data_dir(config, get_platform()) / "workgraph.sqlite3")
    Migrator(db).migrate()
    store = CheckoutStore(db)
    try:
        if args.worktree_command == "pin" and args.check_newer:
            return _cmd_worktree_check_newer(args, store)
        if args.worktree_command == "pin" and (
            args.apply or args.proof_command or args.incident or args.work_item
        ):
            raise ValueError(
                "--apply, --proof-command, --incident and --work-item "
                "need --check-newer"
            )
        if args.worktree_command == "pin" and args.from_file is not None:
            return _cmd_worktree_pin_from(args, store)
        if args.worktree_command == "pin":
            if args.repo is None or args.name is None or not args.ref:
                raise ValueError("give REPO NAME --ref REF, or --from FILE")
            checkout, action = pin_worktree(
                store,
                args.repo,
                args.name,
                args.ref,
                path=args.path,
                role=args.role,
                evidence=args.evidence,
                fetch=args.fetch,
            )
            print(
                f"{action} {checkout.path} at {args.ref} "
                f"({(checkout.pinned_sha or '')[:12]}), role={checkout.role}"
            )
            print(
                "the daemon indexes it on discovery; check: workgraph repos health "
                f"{checkout.path}"
            )
            return 0
        if args.worktree_command == "role":
            path = args.path.expanduser().resolve()
            existing = store.get(path)
            store.upsert(
                path,
                repo_path=existing.repo_path if existing else path,
                name=existing.name if existing else path.name,
                role=args.role,
                ref=existing.ref if existing else None,
                pinned_sha=existing.pinned_sha if existing else None,
                evidence=existing.evidence if existing else None,
            )
            print(f"{path}: role={args.role}")
            return 0
        rows = [describe(c) for c in store.list(repo=args.repo, role=args.role)]
        if args.json:
            print(_json.dumps(rows, indent=2))
            return 0
        if not rows:
            print("no checkouts with a role (every checkout is a developer checkout)")
        for r in rows:
            state = (
                "missing"
                if not r["present"]
                else (
                    "DRIFTED"
                    if r["drifted"]
                    else "at pin" if r["drifted"] is False else "-"
                )
            )
            print(
                f"{r['role']:9} {r['path']}  ref={r['ref'] or '-'} "
                f"{(r['pinned_sha'] or '')[:12]} [{state}] codegraph={r['codegraph']}"
            )
            if r["evidence"]:
                print(f"          evidence: {r['evidence']}")
        return 0
    except ValueError as exc:
        print(f"worktree {args.worktree_command}: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


def _cmd_worktree_check_newer(args: argparse.Namespace, store: object) -> int:
    """``worktree pin --check-newer``: newer-tag candidates, proofs, rollback."""
    import json as _json
    import shlex

    from workgraph.agents.context import HubPaths
    from workgraph.checkouts import CheckoutStore
    from workgraph.drift import apply_proven, check_checkout, record_drift

    assert isinstance(store, CheckoutStore)
    if args.ref or args.from_file is not None:
        raise ValueError("--check-newer takes no --ref or --from")
    repo_filter = str(args.repo) if args.repo is not None else None
    pins = [c for c in store.list(repo=repo_filter) if c.ref and c.pinned_sha]
    if args.name:
        pins = [c for c in pins if c.name == args.name]
    proof = shlex.split(args.proof_command) if args.proof_command else None
    results = []
    for checkout in pins:
        result = check_checkout(
            checkout,
            fetch=not args.no_fetch,
            proof_argv=proof,
            incident=args.incident,
        )
        if args.apply and not result["skipped"]:
            outcome = apply_proven(store, checkout, result)
            moved = store.get(checkout.path)
            if outcome["action"] == "moved" and moved is not None:
                # Drift is now measured from the new pin (local tags, no fetch).
                result = check_checkout(moved, fetch=False, incident=args.incident)
            result["apply"] = outcome
        results.append(result)
    hub = HubPaths.default()
    new = record_drift(hub.agents_dir, results)
    if args.work_item and new:
        from workgraph.agents.worklog import safe_project, start_item

        for r in new:
            item = start_item(
                hub,
                f"Pinned ref drift: {r['name']} at {r['ref']}",
                safe_project(Path(r["repo"]).name),
                next_steps=[
                    "prove a candidate with your own command, then: workgraph "
                    f"worktree pin {r['repo']} {r['name']} --check-newer "
                    "--proof-command ... --apply"
                ],
                gaps=[
                    c["tag"] + " (candidate, not proven)" for c in r["candidates"][:10]
                ],
                title_trim=True,
            )
            r["work_item"] = item["id"]
    if args.json:
        print(_json.dumps(results, indent=2))
        return 0
    if not pins:
        print("no pinned checkouts (workgraph worktree pin REPO NAME --ref TAG)")
    for r in results:
        print(f"{r['path']}  pinned at {r['ref']} ({(r['pinned_sha'] or '')[:12]})")
        if r["evidence"]:
            print(f"  pin evidence: {r['evidence']}")
        if r["skipped"]:
            print(f"  skipped: {r['skipped']}")
            continue
        if r["fetch_error"]:
            print(f"  git fetch failed (local tags only): {r['fetch_error']}")
        if not r["candidates"]:
            print(f"  no newer tag in series {r['series']}")
        for c in r["candidates"]:
            print(f"  candidate {c['tag']} ({(c['sha'] or '')[:12]}): not proven")
        for p in r["proofs"]:
            mark = "PROVEN" if p["proven"] else "not proven"
            why = f" ({p['reason']})" if p["reason"] else ""
            print(f"  proof {p['tag']} [{p['relation']}] {mark}{why}: {p['evidence']}")
        for e in r["proof_errors"]:
            print(f"  proof command failed: {e}")
        if r["rollback"]:
            print(
                f"  ROLLBACK: proven {r['rollback']['tag']} is older than the pin "
                f"{r['ref']}"
            )
        if r["recovery"]:
            print(
                f"  recovery candidates after {args.incident}: "
                + ", ".join(r["recovery"])
            )
        if "apply" in r:
            a = r["apply"]
            print(f"  apply: {a['action']} {a.get('tag', '')} {a.get('reason', '')}")
        if "work_item" in r:
            print(f"  work item {r['work_item']}")
    if new:
        print(f"{len(new)} pin(s) with new drift; listed in the hub review")
    return 0


def _cmd_worktree_pin_from(args: argparse.Namespace, store: object) -> int:
    """``worktree pin --from FILE``: pin each line, report each, keep going."""
    from workgraph.checkouts import CheckoutStore, pin_from_lines

    assert isinstance(store, CheckoutStore)
    if args.repo is not None or args.ref:
        raise ValueError("--from takes no REPO or --ref; put them in the file")
    source = args.from_file
    text = sys.stdin.read() if str(source) == "-" else source.read_text("utf-8")
    known: dict[str, Path] = {}
    try:
        _db, _groups, repos = _open_group_store(args.config)
        try:
            for repo in repos.list_repos():
                known.setdefault(repo.path.name, repo.path)
        finally:
            _db.close()
    except (OSError, ValueError, sqlite3.Error):  # names are optional; paths work
        known = {}
    results = pin_from_lines(
        store,
        text,
        name=args.name or args.role,
        role=args.role,
        fetch=args.fetch,
        base_dir=Path.cwd(),
        resolve_repo=known.get,
    )
    if not results:
        print("worktree pin --from: no 'repo ref evidence' lines found")
        return 1
    failed = 0
    for r in results:
        mark = "ok  " if r.ok else "FAIL"
        print(f"{mark} line {r.line_no}: {r.repo} {r.ref or '-'}: {r.message}")
        failed += 0 if r.ok else 1
    print(
        f"{len(results) - failed} pinned, {failed} failed; "
        "the daemon indexes new worktrees on discovery"
    )
    return 1 if failed else 0


def _cmd_preflight(args: argparse.Namespace) -> int:
    from workgraph.agents.hub.preflight import run_preflight

    if args.history:
        return _cmd_preflight_history(args)
    try:
        findings = run_preflight(args.repo.expanduser().resolve(), staged=args.staged)
    except ValueError as exc:
        print(f"preflight: {exc}", file=sys.stderr)
        return 2
    for f in findings:
        where = f"{f.path}:{f.line}" if f.line else f.path
        print(f"{f.kind:12} {where}  ({f.rule})")
    if not findings:
        print("preflight: nothing found")
        return 0
    print(f"preflight: {len(findings)} finding(s); values are never printed")
    return 1


def _cmd_preflight_history(args: argparse.Namespace) -> int:
    import json

    from workgraph.agents.hub.preflight import rotation_todos, scan_history

    repo = args.repo.expanduser().resolve()
    try:
        findings = scan_history(repo, since=args.since)
    except ValueError as exc:
        print(f"preflight: {exc}", file=sys.stderr)
        return 2
    todos = rotation_todos(repo, findings) if findings and not args.no_todo else []
    if args.json:
        print(json.dumps({
            "findings": [
                {"commit": f.commit, "path": f.path, "rule": f.rule,
                 "strong": f.strong, "branches": list(f.branches)}
                for f in findings
            ],
            "todos": [{"id": i, "state": s} for i, s in todos],
        }, indent=2))  # fmt: skip
        return 1 if findings else 0
    for f in findings:
        where = ", ".join(f.branches[:3]) or "?"
        if len(f.branches) > 3:
            where += f" (+{len(f.branches) - 3} more)"
        label = "secret" if f.strong else "check"
        print(f"{label:7} {f.commit[:9]} {f.path}  ({f.rule})  on: {where}")
    for iid, state in todos:
        print(f"todo {iid}: rotate ({state})")
    if not findings:
        print("preflight --history: nothing found in pushed history")
        return 0
    print(
        f"preflight --history: {len(findings)} finding(s); values are never printed. "
        "Rotate each 'secret' (removing it from history does not un-leak it); "
        "look at each 'check' (a heuristic match) and rotate it if it is real."
    )
    return 1


def _cmd_graphify_ignore(args: argparse.Namespace) -> int:
    from workgraph.index_health import suggest_ignores, write_ignores

    repo = args.repo.expanduser().resolve()
    suggestions = suggest_ignores(repo)
    if not suggestions:
        print("nothing to suggest: no tracked data or binary files left unignored")
        return 0
    for pattern, count in suggestions:
        print(f"{pattern:16} # {count} tracked file(s)")
    if args.write:
        path = write_ignores(repo, [p for p, _ in suggestions])
        print(f"appended {len(suggestions)} line(s) to {path}")
    else:
        print("add --write to append these to .graphifyignore")
    return 0


def _cmd_repos(args: argparse.Namespace) -> int:
    if args.repos_command == "health":
        return _cmd_repos_health(args)
    if args.repos_command == "environment":
        return _cmd_repos_environment(args)
    if args.repos_command != "group":
        print(f"unknown repos command: {args.repos_command}", file=sys.stderr)
        return 2
    cmd = args.group_command
    try:
        if cmd == "create":
            db, store, _repos = _open_group_store(args.config)
            try:
                group = store.create(args.name)
            finally:
                db.close()
            print(f"created group {group.name} ({group.id})")
            return 0
        if cmd == "add":
            db, store, _repos = _open_group_store(args.config)
            try:
                if store.get_by_name(args.name) is None:
                    print(f"unknown group: {args.name}", file=sys.stderr)
                    return 1
                for path in args.paths:
                    key = repo_key_for_path(path)
                    store.add_member(args.name, key)
                    print(f"added {key} to {args.name}")
            finally:
                db.close()
            return 0
        if cmd == "list":
            db, store, _repos = _open_group_store(args.config)
            try:
                rows = store.list_groups_with_members()
            finally:
                db.close()
            if not rows:
                print("(no groups)")
                return 0
            for group, members in rows:
                print(f"{group.name}\t{group.id}\tmembers={len(members)}")
                for m in members:
                    print(f"  {m.repo_key}")
            return 0
        if cmd == "suggest":
            db, store, repos = _open_group_store(args.config)
            try:
                before = {(g.id, g.name) for g in store.list_groups()}
                suggestions = suggest_groups(repos.list_repos(status=RepoStatus.ACTIVE))
                after = {(g.id, g.name) for g in store.list_groups()}
            finally:
                db.close()
            if before != after:
                print(
                    "internal error: suggest mutated groups",
                    file=sys.stderr,
                )
                return 1
            if not suggestions:
                print("(no suggestions)")
                return 0
            for s in suggestions:
                print(f"{s.suggestion_id}\t{s.reason}")
                for path in s.member_paths:
                    print(f"  {path}")
            return 0
        if cmd == "accept":
            if not args.confirm:
                print(
                    "refusing to accept suggestion without --confirm "
                    "(suggestions are never applied silently)",
                    file=sys.stderr,
                )
                return 1
            db, store, repos = _open_group_store(args.config)
            try:
                suggestions = suggest_groups(repos.list_repos(status=RepoStatus.ACTIVE))
                suggestion = find_suggestion(suggestions, args.suggestion)
                if suggestion is None:
                    print(
                        f"unknown suggestion: {args.suggestion}",
                        file=sys.stderr,
                    )
                    return 1
                group = accept_suggestion(store, suggestion, confirm=True)
                sid = suggestion.suggestion_id
            finally:
                db.close()
            print(f"accepted {sid} → group {group.name}")
            return 0
    except (ValueError, KeyError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"unknown group command: {cmd}", file=sys.stderr)
    return 2


def _cmd_repos_environment_expect(args: argparse.Namespace) -> int:
    from workgraph.discovery.groups import repo_key_for_path

    key = repo_key_for_path(args.repo)
    db, _groups, _repos = _open_group_store(args.config)
    try:
        envs = EnvironmentStore(db)
        if args.clear:
            gone = envs.clear_expected_ref(args.environment, key)
            print(f"{key}: {'cleared' if gone else 'had no'} expected ref")
            return 0
        kind = "tag" if args.tag else "ref"
        ref = args.tag or args.ref
        envs.set_expected_ref(args.environment, key, ref, kind=kind)
    finally:
        db.close()
    print(f"{args.environment}: {key} expects {kind} {ref}")
    return 0


def _cmd_repos_environment_status(args: argparse.Namespace) -> int:
    import json as _json

    from workgraph.discovery.environments import environment_status

    db, _groups, _repos = _open_group_store(args.config)
    try:
        rows = environment_status(EnvironmentStore(db), args.environment)
    finally:
        db.close()
    if args.json:
        print(_json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("(no environments)")
        return 0
    off = 0
    for r in rows:
        branch_ok = r["on_expected_branch"]
        line = (
            f"{r['environment']}\t{r['repo']}\tbranch={r['current_branch'] or '?'}"
            f" expected={r['expected_branch']}"
            f" [{'ok' if branch_ok else 'unknown' if branch_ok is None else 'OFF'}]"
        )
        if "expect_ref" in r:
            at = r["at_expected_ref"]
            verdict = "at" if at else "unknown" if at is None else "NOT AT"
            line += (
                f" {r['expect_kind']}={r['expect_ref']} [{verdict}; {r['ref_state']}]"
            )
            off += 1 if at is False else 0
        off += 1 if branch_ok is False and "expect_ref" not in r else 0
        print(line)
    return 1 if off else 0


def _cmd_repos_environment(args: argparse.Namespace) -> int:
    cmd = args.environment_command
    try:
        if cmd == "suggest":
            db, _groups, repos = _open_group_store(args.config)
            try:
                envs = EnvironmentStore(db)
                before = {(e.id, e.name) for e in envs.list_environments()}
                suggestions = suggest_environments(repos.list_repos())
                after = {(e.id, e.name) for e in envs.list_environments()}
            finally:
                db.close()
            if before != after:
                print(
                    "internal error: suggest mutated environments",
                    file=sys.stderr,
                )
                return 1
            if not suggestions:
                print("(no suggestions)")
                return 0
            for s in suggestions:
                print(f"{s.suggestion_id}\t{s.reason}")
                for path, branch in zip(s.member_paths, s.branches, strict=True):
                    print(f"  {path} @ {branch}")
            return 0
        if cmd == "add":
            if not args.confirm:
                print(
                    "refusing to add environment from suggestion without --confirm "
                    "(suggestions are never applied silently)",
                    file=sys.stderr,
                )
                return 1
            db, _groups, repos = _open_group_store(args.config)
            try:
                envs = EnvironmentStore(db)
                suggestions = suggest_environments(repos.list_repos())
                suggestion = find_environment_suggestion(suggestions, args.suggestion)
                if suggestion is None:
                    print(
                        f"unknown suggestion: {args.suggestion}",
                        file=sys.stderr,
                    )
                    return 1
                env = accept_environment_suggestion(envs, suggestion, confirm=True)
                sid = suggestion.suggestion_id
            finally:
                db.close()
            print(f"added {sid} → environment {env.name}")
            return 0
        if cmd == "expect":
            return _cmd_repos_environment_expect(args)
        if cmd == "status":
            return _cmd_repos_environment_status(args)
    except (ValueError, KeyError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"unknown environment command: {cmd}", file=sys.stderr)
    return 2


def _cmd_watch(args: argparse.Namespace) -> int:
    config = load_watch_config(args.config)
    if args.log_level:
        config = replace(
            config,
            logging=replace(config.logging, level=str(args.log_level)),
        )
    background = bool(getattr(args, "background", False))
    # Force logging so --log-level applies even when container configures later.
    configure_logging(config.logging, force=True, background=background)
    try:
        app = prepare_watch_app(
            config=config, configure_logs=False, background=background
        )
    except InstanceConflictError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ToolNotFoundError as exc:
        # Enabled plugin declared but binary missing — clear message, no traceback.
        print(str(exc), file=sys.stderr)
        return 1
    if args.once:
        return app.run_once()
    from workgraph import featurelog

    # the daemon runs until launchd or a self-install restarts it (often
    # SIGKILL): its missing end line is that restart, not a stall
    # (2026-12-17 07:38 "watch: stalled" after a reinstall)
    featurelog.serving()
    return app.run()


def _daemon_label() -> str:
    # Internal/test-only override so an isolated LaunchAgent label can be
    # exercised end-to-end through this CLI without touching a real,
    # possibly-running production daemon under com.workgraph.watch. Not a
    # documented user-facing knob. See Investigation 018.
    return os.environ.get("WORKGRAPH_LAUNCH_AGENT_LABEL", LAUNCH_AGENT_LABEL)


def _update_daemon_label() -> str:
    """Label for the second, update-checker LaunchAgent (ADR-0038).

    Honors its own override first. Otherwise, when the watch daemon's own
    label has been test-isolated via ``WORKGRAPH_LAUNCH_AGENT_LABEL``, derive
    an isolated update-checker label from it too (``<label>.update``) rather
    than falling through to the real production
    ``com.workgraph.update`` — a test that isolates one LaunchAgent should
    not accidentally still touch the other, real one.
    """
    override = os.environ.get("WORKGRAPH_UPDATE_LAUNCH_AGENT_LABEL")
    if override:
        return override
    base = _daemon_label()
    if base == LAUNCH_AGENT_LABEL:
        return UPDATE_LAUNCH_AGENT_LABEL
    return f"{base}.update"


def _cmd_daemon_install(args: argparse.Namespace) -> int:
    label = _daemon_label()
    config, config_path = provision_daemon_config(
        args.config,
        platform=get_platform(),
        self_update_source=resolve_self_update_source(),
    )
    path = install_launch_agent(
        config,
        config_path=config_path,
        load=bool(getattr(args, "load", False)),
        label=label,
    )
    print(f"installed LaunchAgent: {path}")
    print(f"config: {config_path}")
    if not getattr(args, "load", False):
        # Both forms are documented equally (README); mention the shorter
        # top-level alias first since it's now the primary surface, but keep
        # the nested form too so `daemon install` output stays self-contained
        # for anyone only using the nested form.
        print("not started (run: workgraph start — same as: workgraph daemon start)")
    return 0


def backup_database(data_dir: Path, *, now: float | None = None) -> Path | None:
    """Copy ``data_dir``'s database next to ``data_dir`` before a deletion.

    Uses SQLite's online backup API, so the copy is consistent even while the
    WAL holds uncommitted pages. Returns the backup path, or None when there
    is no database to save. Plan item E6 / RISKS R25.
    """
    source = data_dir / "workgraph.sqlite3"
    if not source.is_file():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    folder = data_dir.parent / f"{data_dir.name}-uninstall-backup-{stamp}"
    folder.mkdir(parents=True, exist_ok=False)
    target = folder / source.name
    src = _state.connect(source, readonly=True)
    try:
        dst = _state.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    os.chmod(target, 0o600)
    return target


def _cmd_daemon_uninstall(args: argparse.Namespace) -> int:
    label = _daemon_label()
    config, _config_path = load_daemon_cli_config(
        args.config,
        platform=get_platform(),
    )
    data_dir = resolve_data_dir(config, get_platform())
    health = inspect_data_dir(data_dir)
    group_count = health.repo_group_count or 0
    edge_count = health.cross_repo_edge_count or 0
    if (group_count or edge_count) and not args.confirm:
        print(
            f"refusing to uninstall {data_dir}: holds real state "
            f"(repo_groups={group_count}, cross_repo_edges={edge_count}). "
            "Pass --confirm to permanently delete it — uninstall never "
            "removes accumulated cross-repo state silently.",
            file=sys.stderr,
        )
        return 1
    if group_count or edge_count:
        if not args.no_backup:
            try:
                backup = backup_database(data_dir)
            except (OSError, sqlite3.Error) as exc:
                print(
                    f"refusing to uninstall {data_dir}: could not back up the "
                    f"database first ({exc}). Pass --no-backup to delete anyway.",
                    file=sys.stderr,
                )
                return 1
            if backup is not None:
                print(f"backed up the database to {backup}")
        print(
            f"WARNING: deleting {data_dir} — "
            f"repo_groups={group_count}, cross_repo_edges={edge_count} will be lost"
        )
    had_plist, removed = uninstall_daemon(
        unload=not args.no_load,
        config_path=args.config,
        platform=get_platform(),
        label=label,
    )

    # Also remove the update-checker LaunchAgent (ADR-0038), if present.
    # No accumulated state to protect here (unlike the watch daemon's
    # data_dir above) — it's just a plist, so no --confirm gate needed.
    update_label = _update_daemon_label()
    had_update_plist = launch_agent_installed(label=update_label)
    uninstall_launch_agent(unload=not args.no_load, label=update_label)

    if had_plist or removed:
        if had_plist:
            print("uninstalled LaunchAgent")
        else:
            print("LaunchAgent already absent")
        if removed:
            for path in removed:
                print(f"removed: {path}")
        else:
            print("no daemon state directories to remove")
    else:
        print("already uninstalled (nothing to remove)")
    if had_update_plist:
        print(f"uninstalled update-checker LaunchAgent ({update_label})")
    return 0


def _cmd_daemon_start(args: argparse.Namespace) -> int:
    del args  # start takes no config: no data_dir resolution needed (see ADR-0018)
    label = _daemon_label()
    start_daemon(label=label)
    print("started")
    return 0


def _cmd_daemon_stop(args: argparse.Namespace) -> int:
    label = _daemon_label()
    config, _config_path = load_daemon_cli_config(
        args.config,
        platform=get_platform(),
    )
    data_dir = resolve_data_dir(config, get_platform())
    stop_daemon(data_dir, label=label)
    print("stopped")
    return 0


def _cmd_daemon_restart(args: argparse.Namespace) -> int:
    """Stop (idempotent) then start.

    ``stop`` needs a resolved ``data_dir`` (same as the ``stop`` verb, per
    the config-resolution asymmetry noted in ADR-0018); ``start`` does not.
    ``stop_daemon`` is already idempotent when nothing is running (see its
    docstring in daemon.py), so a restart while stopped falls straight
    through to ``start_daemon`` with no special-cased branch or message —
    the same precedent ``stop`` itself already sets by printing "stopped"
    unconditionally regardless of prior state.
    """
    label = _daemon_label()
    config, _config_path = load_daemon_cli_config(
        args.config,
        platform=get_platform(),
    )
    data_dir = resolve_data_dir(config, get_platform())
    stop_daemon(data_dir, label=label)
    start_daemon(label=label)
    print("restarted")
    return 0


def _cmd_daemon_status(args: argparse.Namespace) -> int:
    label = _daemon_label()
    config, status_config_path = load_daemon_cli_config(
        args.config,
        platform=get_platform(),
    )
    data_dir = resolve_data_dir(config, get_platform())
    status = probe_status(data_dir, config_path=status_config_path, label=label)
    print(f"state={status.state}")
    print(f"installed={status.installed}")
    print(f"loaded={status.loaded}")
    print(f"data_dir={status.data_dir}")
    print(f"data_dir_exists={status.data_dir_exists}")
    cfg_disp = status_config_path if status_config_path is not None else "-"
    print(f"config={cfg_disp}")
    print(f"lock={status.lock_path}")
    print(f"socket={status.socket_path}")
    print(f"pid={status.pid if status.pid is not None else '-'}")
    print(f"responsive={status.responsive}")
    print(f"detail={status.detail}")
    # Distinguish states for scripts without collapsing stale/running.
    if status.state == DaemonState.RUNNING and status.responsive:
        return 0
    if status.state == DaemonState.NOT_RUNNING:
        return 3
    if status.state == DaemonState.STALE:
        return 4
    # running but not responsive
    return 5


# One dispatch table shared by `_cmd_daemon` (nested `daemon <verb>`) and
# `main()` (top-level `workgraph <verb>` aliases) — same function objects,
# so the two surfaces cannot diverge in behavior (see _DAEMON_VERBS).
_DAEMON_DISPATCH: dict[str, Callable[[argparse.Namespace], int]] = {
    "install": _cmd_daemon_install,
    "uninstall": _cmd_daemon_uninstall,
    "start": _cmd_daemon_start,
    "stop": _cmd_daemon_stop,
    "restart": _cmd_daemon_restart,
    "status": _cmd_daemon_status,
}


def _run_daemon_cmd(
    fn: Callable[[argparse.Namespace], int], args: argparse.Namespace
) -> int:
    try:
        return fn(args)
    except (RuntimeError, FileNotFoundError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _cmd_daemon(args: argparse.Namespace) -> int:
    cmd = args.daemon_command
    fn = _DAEMON_DISPATCH.get(cmd)
    if fn is None:
        print(f"unknown daemon command: {cmd}", file=sys.stderr)
        return 2
    return _run_daemon_cmd(fn, args)


def _print_surface_report(report: SurfaceReport) -> None:
    h = report.health
    print(f"=== {report.surface} ===")
    print(f"config={report.config_path if report.config_path is not None else '-'}")
    print(f"data_dir={report.data_dir}")
    print(f"data_dir_exists={h.data_dir_exists}")
    print(f"sqlite_exists={h.sqlite_exists}")
    print(f"schema_version={h.schema_version}")
    groups_disp = "-" if h.repo_group_count is None else str(h.repo_group_count)
    if h.repo_group_names:
        groups_disp += f" ({', '.join(h.repo_group_names)})"
    print(f"repo_groups={groups_disp}")
    edges_disp = (
        "-" if h.cross_repo_edge_count is None else str(h.cross_repo_edge_count)
    )
    print(f"cross_repo_edges={edges_disp}")
    print(f"latest_edge_computed_at={h.latest_edge_computed_at or '-'}")
    gen_disp = (
        "-" if h.latest_edge_generation is None else str(h.latest_edge_generation)
    )
    print(f"latest_edge_generation={gen_disp}")
    if report.daemon_status is not None:
        s = report.daemon_status
        print(f"daemon_state={s.state}")
        print(f"daemon_installed={s.installed}")
        print(f"daemon_loaded={s.loaded}")
        print(f"daemon_responsive={s.responsive}")
    for d in report.tool_binaries:
        which_disp = d.which_now if d.which_now is not None else "-"
        print(
            f"tool_binary.{d.tool_name}={d.configured_path} "
            f"exists={d.exists} executable={d.executable} "
            f"which_now={which_disp} drifted={d.drifted}"
        )
    print(f"failed_jobs={h.failed_job_count}")
    # One line per repo + kind + cause (plan E3): 105 rows of one repo's
    # timeouts read as one problem, not 105. `workgraph jobs` acts on them.
    for g in h.failure_groups:
        print(
            f"  failed_group repo_path={g.repo_path or '-'} kind={g.kind} "
            f"cause={g.cause} count={g.count} last_failed_at={g.last_failed_at} "
            f"error={g.sample_error or '-'}"
        )
    if h.failure_groups:
        print("  -> `workgraph jobs list|retry|clear [--repo NAME]`")
    trend_disp = "-" if h.failure_trend_count is None else str(h.failure_trend_count)
    print(f"failure_trends={trend_disp}")
    for t in h.failure_trends or ():
        print(
            f"  failure_trend.{t.coalesce_key} failure_count={t.failure_count} "
            f"first_failed_at={t.first_failed_at} last_failed_at={t.last_failed_at}"
        )
    print()


def _cmd_doctor(args: argparse.Namespace) -> int:
    """Diagnose multi-surface data_dir split-brain, read-only (R17)."""
    try:
        report: DoctorReport = run_doctor(
            config_path=args.config,
            probe_daemon=not args.no_daemon_status,
        )
    except (RuntimeError, FileNotFoundError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    for surface in report.surfaces:
        _print_surface_report(surface)

    print("=== summary ===")
    print(f"log_file={report.log_file}")
    print(f"distinct_data_dirs={len(report.distinct_data_dirs)}")
    for path in report.distinct_data_dirs:
        print(f"  {path}")
    print(f"split_brain={report.split_brain}")
    if report.cwd_project_config is not None:
        print(f"cwd_project_config={report.cwd_project_config}")
    for r in report.registered_mcp:
        print(
            f"registered_mcp.{r.name} data_dir={r.data_dir} "
            f"source={r.source} matches_daemon={r.matches_daemon}"
        )
    print(f"WORKGRAPH_GROUP={report.requested_group or '-'}")
    if report.group_missing_on:
        print(f"group_missing_on={','.join(report.group_missing_on)}")
    else:
        print("group_missing_on=-")
    if report.stale_tool_binaries:
        print(f"stale_tool_binaries={','.join(report.stale_tool_binaries)}")
    else:
        print("stale_tool_binaries=-")
    if report.failed_job_surfaces:
        print(f"failed_jobs={','.join(report.failed_job_surfaces)}")
    else:
        print("failed_jobs=-")
    if report.trending_failure_surfaces:
        print(f"failure_trends={','.join(report.trending_failure_surfaces)}")
    else:
        print("failure_trends=-")
    # ADR-0037 (c): a nudge, not a failure class — deliberately does not
    # affect the exit code below, unlike every other block in this function.
    if report.nested_repo_hints:
        print(f"nested_repo_hints={len(report.nested_repo_hints)}")
        for h in report.nested_repo_hints:
            print(f"  nested={h.nested_path} under repo={h.parent_repo}")
    else:
        print("nested_repo_hints=-")
    # ADR-0051: informational, like nested_repo_hints (no exit-code change).
    if report.repos_without_index:
        print(f"repos_without_index={len(report.repos_without_index)}")
        for line in report.repos_without_index[:10]:
            print(f"  {line}")
        print(
            "  -> the daemon builds them on the next change; details: "
            "`workgraph repos health`"
        )
    else:
        print("repos_without_index=-")

    if report.split_brain_explained:
        print(
            f"\nNOTE: CLI commands run in this folder use its project-local "
            f"{report.cwd_project_config} (a different data_dir from the "
            "daemon's). Every registered workgraph MCP server reads the "
            "daemon's data_dir, so AI agents are not affected. Run from "
            "another folder, or pass --config, to use the daemon's data.",
            file=sys.stderr,
        )
    elif report.split_brain:
        print(
            "\nWARNING: surfaces resolved different data_dirs — "
            "answers from one surface will not reflect writes made "
            "through another (Investigation 016/017 failure class).",
            file=sys.stderr,
        )
        return 1
    if report.group_missing_on:
        print(
            f"\nWARNING: WORKGRAPH_GROUP={report.requested_group!r} does not "
            f"exist on: {', '.join(report.group_missing_on)} "
            "(Investigation 019 naming-mismatch failure class).",
            file=sys.stderr,
        )
        return 1
    if report.stale_tool_binaries:
        stale = ", ".join(report.stale_tool_binaries)
        print(
            "\nWARNING: a configured [tools.*] binary override no longer "
            "matches reality — either the pinned path is missing/"
            "non-executable, or it no longer matches a fresh PATH lookup "
            f"for that tool (R28 failure class): {stale}",
            file=sys.stderr,
        )
        return 1
    if report.failed_job_surfaces:
        failed = ", ".join(report.failed_job_surfaces)
        print(
            "\nWARNING: a job reached terminal FAILED after exhausting "
            "retries — nothing re-drives it automatically until the next "
            "signal for that repo (R34 failure class): "
            f"{failed}. See `workgraph jobs list`; then `workgraph jobs "
            "retry` or `workgraph jobs clear --yes`.",
            file=sys.stderr,
        )
        return 1
    if report.trending_failure_surfaces:
        trending = ", ".join(report.trending_failure_surfaces)
        print(
            "\nWARNING: a coalesce_key has failed one or more times since "
            "its last success — visible even if it currently shows no "
            "terminal FAILED row (a mid-backoff/cycling repo, R34's "
            "residual gap; ADR-0036): "
            f"{trending}",
            file=sys.stderr,
        )
        return 1
    return 0


def _cmd_jobs(args: argparse.Namespace) -> int:
    """``workgraph jobs list|retry|clear`` on the daemon's database (plan E3)."""
    from workgraph.jobs.failures import (
        clear_failed,
        load_failure_groups,
        retry_failed,
    )

    config, _config_path = load_daemon_cli_config(args.config, platform=get_platform())
    data_dir = resolve_data_dir(config, get_platform())
    db_path = data_dir / "workgraph.sqlite3"
    if not db_path.is_file():
        print(f"no database at {db_path}; nothing to do")
        return 0
    db = Database(db_path)
    try:
        if args.jobs_command == "list":
            groups = load_failure_groups(db, repo=args.repo)
            if not groups:
                print("no failed jobs")
            for g in groups:
                print(
                    f"{g.count:4}x {g.cause:13} {g.kind:16} "
                    f"{g.repo_path or '-'}\n      last {g.last_failed_at}: "
                    f"{g.sample_error or '-'}"
                )
            return 0
        if args.jobs_command == "retry":
            count = retry_failed(db, repo=args.repo)
            print(f"re-queued {count} job(s); the daemon runs them now")
            return 0
        count = clear_failed(
            db,
            repo=args.repo,
            older_than_days=args.older_than,
            dry_run=not args.yes,
        )
        if args.yes:
            print(f"deleted {count} failed job row(s)")
        else:
            print(f"would delete {count} failed job row(s); add --yes to delete")
        return 0
    finally:
        db.close()


def _cmd_stats(args: argparse.Namespace) -> int:
    """Local-only tool_call_log / jobs maintenance (ADR-0033). Phase B
    reporting is deliberately deferred — this is --purge* only for now.
    """
    if not args.purge and not args.purge_resolved_jobs:
        print(
            "no action given; pass --purge to delete all logged "
            "tool_call_log rows, or --purge-resolved-jobs to delete "
            "superseded terminal jobs rows (reporting is not built yet "
            "— ADR-0033 Phase B, deferred)",
            file=sys.stderr,
        )
        return 2
    config = load_watch_config(args.config)
    data_dir = resolve_data_dir(config, get_platform())
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    try:
        if args.purge:
            deleted = ToolCallLogStore(db).purge()
            print(f"purged {deleted} tool_call_log row(s)")
        if args.purge_resolved_jobs:
            deleted_jobs = JobStore(db).purge_resolved()
            print(f"purged {deleted_jobs} resolved jobs row(s)")
    finally:
        db.close()
    return 0


def _wait_daemon_responsive(
    data_dir: Path,
    *,
    config_path: Path | None,
    label: str,
    timeout: float = 10.0,
    poll: float = 0.2,
) -> DaemonStatus:
    """Poll ``probe_status`` until running+responsive or ``timeout`` elapses.

    ``start_daemon`` returns as soon as launchd accepts the bootstrap/
    kickstart request — the process itself still needs a moment to bind its
    IPC socket. A single immediate probe right after ``start_daemon``
    returns would spuriously report not-yet-responsive on a slow machine
    (same class of timing gap ``_settle_loaded`` guards against for
    ``loaded``, just one level up the stack for ``responsive``).
    """
    deadline = time.monotonic() + timeout
    status = probe_status(data_dir, config_path=config_path, label=label)
    while time.monotonic() < deadline:
        if status.state == DaemonState.RUNNING and status.responsive:
            return status
        time.sleep(poll)
        status = probe_status(data_dir, config_path=config_path, label=label)
    return status


def _cmd_setup(args: argparse.Namespace) -> int:
    """One-shot: provision config, install, and start the LaunchAgent.

    Composes existing idempotent primitives — ``provision_daemon_config`` +
    ``install_launch_agent(load=False)`` + ``start_daemon()`` — into a
    single command. ``daemon install`` alone only writes the plist
    (``load=False`` default) and ``daemon start`` is a separate command
    today; this is the "run once, zero further manual steps" entry point.
    Safe to re-run: ``start_daemon``'s own kickstart-without-force path
    means an already-healthy daemon is not torn down.

    Also provisions the update-checker LaunchAgent (ADR-0038): a second,
    distinct plist (``UPDATE_LAUNCH_AGENT_LABEL``) on a ``StartInterval``
    schedule that runs ``workgraph update`` periodically, so the watch
    daemon keeps itself current without a developer re-running
    ``uv tool install --force`` by hand.
    """
    label = _daemon_label()
    update_label = _update_daemon_label()
    plat = get_platform()
    if plat.name != "darwin":
        print(
            f"workgraph setup is macOS-only (this platform is {plat.name!r}); "
            "Linux/Windows daemon support is not built yet "
            "(docs/architecture/MILESTONES.md). Run `workgraph watch` in "
            "the foreground instead — discovery/sync themselves are "
            "cross-platform, only the persistent background daemon is not.",
            file=sys.stderr,
        )
        return 2

    config, config_path = provision_daemon_config(
        args.config,
        platform=plat,
        self_update_source=resolve_self_update_source(),
    )
    install_launch_agent(config, config_path=config_path, load=False, label=label)
    start_daemon(label=label)
    install_update_checker_launch_agent(platform=plat, label=update_label, load=True)

    data_dir = resolve_data_dir(config, plat)
    status = _wait_daemon_responsive(data_dir, config_path=config_path, label=label)
    print(f"config={config_path}")
    print(f"data_dir={data_dir}")
    print(f"state={status.state}")
    print(f"installed={status.installed}")
    print(f"loaded={status.loaded}")
    print(f"responsive={status.responsive}")
    print(f"update_checker_label={update_label}")
    if status.state == DaemonState.RUNNING and status.responsive:
        print(
            "workgraph is set up: every git repo discovered under $HOME "
            "(and any repo_group members outside it) is now watched "
            "automatically — CodeGraph sync + Graphify update run on every "
            "commit/checkout/merge/rebase/pull/reset that moves HEAD or "
            "refs, regardless of whether it came from a manual `git` "
            "command, an IDE, or an agent. workgraph itself now also "
            "keeps its own build current automatically (checked every "
            "24h; run `workgraph update` any time to check on demand)."
        )
        return 0
    print(
        "WARNING: daemon did not report running+responsive within the "
        "startup window (it may still be starting) — re-check shortly with "
        "`workgraph daemon status`.",
        file=sys.stderr,
    )
    return 1


def _active_repo_paths(config: AppConfig) -> list[Path]:
    """Paths of every ACTIVE repo the watch daemon has discovered (ADR-0041).

    Never raises: an unreadable data dir yields an empty list, so a reindex
    problem can never break the self-update check this command exists for.
    """
    try:
        data_dir = resolve_data_dir(config, get_platform())
        db_path = data_dir / "workgraph.sqlite3"
        if not db_path.is_file():
            return []
        db = Database(db_path)
        try:
            Migrator(db).migrate()
            repos = RepoStore(db).list_repos(status=RepoStatus.ACTIVE)
        finally:
            db.close()
    except Exception as exc:  # best-effort maintenance, never fatal
        _report.exception("workgraph", "_active_repo_paths", exc)
        print(f"reindex: could not list repos: {exc}", file=sys.stderr)
        return []
    return [r.path for r in repos]


def _run_reindex(config: AppConfig, tools: list[str]) -> int:
    """Rebuild ``tools``' indexes in every active repo, printing progress.

    Returns the number of failed repos.
    """
    repo_paths = _active_repo_paths(config)
    print(f"reindex: {len(repo_paths)} active repos; tools={tools}", flush=True)
    failures = 0
    for tool_name in tools:
        started = time.monotonic()

        def _progress(r: ReindexResult) -> None:
            status = "ok" if r.ok else f"FAILED {r.detail}"
            print(f"  {r.tool_name} {r.repo_path}: {status}", flush=True)

        reindexed = reindex_repos(tool_name, repo_paths, on_result=_progress)
        failed = [r for r in reindexed if not r.ok]
        failures += len(failed)
        print(
            f"reindex {tool_name}: ok={len(reindexed) - len(failed)} "
            f"failed={len(failed)} in {time.monotonic() - started:.0f}s",
            flush=True,
        )
    return failures


def _start_background_reindex(
    config: AppConfig, tools: list[str], config_path: Path | None
) -> None:
    """Start ``workgraph reindex`` detached unless one is already running."""
    platform = get_platform()
    data_dir = resolve_data_dir(config, platform)
    running = running_reindex_pid(data_dir)
    if running is not None:
        print(f"reindex: already running (pid {running}); not starting another")
        return
    log_path = platform.default_paths().log_dir / REINDEX_LOG_FILENAME
    try:
        pid = spawn_background_reindex(
            tools, log_path=log_path, config_path=config_path
        )
    except OSError as exc:
        print(f"reindex: could not start background job: {exc}", file=sys.stderr)
        return
    print(f"reindex: started in background (pid {pid}) tools={tools}")
    print(f"reindex: follow progress with: tail -f {log_path}")


def _cmd_reindex(args: argparse.Namespace) -> int:
    """`workgraph reindex`: one rebuild at a time, guarded by a pidfile."""
    config, _config_path = load_daemon_cli_config(args.config, platform=get_platform())
    data_dir = resolve_data_dir(config, get_platform())
    running = running_reindex_pid(data_dir)
    if running is not None:
        print(f"reindex: already running (pid {running}); exiting")
        return 0
    pid_path = reindex_pid_path(data_dir)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(pid_path, f"{os.getpid()}\n")
    print(f"=== reindex started {time.strftime('%Y-%m-%d %H:%M:%S')} ===", flush=True)
    try:
        failures = _run_reindex(config, list(args.tools))
    finally:
        if read_lock_pid(pid_path) == os.getpid():
            pid_path.unlink(missing_ok=True)
    print(f"=== reindex finished {time.strftime('%Y-%m-%d %H:%M:%S')} ===", flush=True)
    return 1 if failures else 0


def _update_agent_hub() -> None:
    """After an update: refresh the official local MCP packages and re-apply the
    agent hub, so new guard rules, hooks and map entries reach every client and
    a moved executable is repaired (ADR-0045). Best-effort, like ADR-0039."""
    try:
        from workgraph.agents.context import HubPaths, SyncContext
        from workgraph.agents.mcp_update import update_mcp_packages
        from workgraph.agents.sync import run_sync

        ctx = SyncContext(HubPaths.default(), echo=print)
        update_mcp_packages(ctx)
        report = run_sync(projects=False, echo=print)
        print(f"agent hub: {len(report.changes)} change(s)")
    except Exception as exc:  # maintenance must not fail the update itself
        _report.exception("workgraph", "_update_agent_hub", exc)
        print(f"agent hub: skipped ({exc})")


def _installed_tool_version() -> tuple[Path, str] | None:
    """The ``uv tool`` install of workgraph and its version, if any."""
    import subprocess

    try:
        where = subprocess.run(
            ["uv", "tool", "dir"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        exe = Path(where.stdout.strip()) / "workgraph" / "bin" / "workgraph"
        if where.returncode != 0 or not exe.is_file():
            return None
        out = subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return exe, (out.stdout.strip().split() or ["?"])[-1]


def _note_development_copy() -> None:
    """Say so when ``workgraph`` is a checkout's development copy (an active
    project ``.venv``): its version is the checkout's, and the copy that
    LaunchAgents and other shells run is the installed tool."""
    from workgraph import source_checkout

    root = source_checkout()
    if root is None:
        return
    print(f"note: this is the development copy in {root} ({__version__}); "
          "it always runs that checkout's code")  # fmt: skip
    found = _installed_tool_version()
    if found:
        print(f"note: installed tool {found[0]} is {found[1]}; this update "
              "updates it (run `deactivate` to use it in this shell)")  # fmt: skip


def _cmd_update(args: argparse.Namespace) -> int:
    """Run the self-update check on demand (same check the update-checker
    LaunchAgent runs automatically every 24h once `workgraph setup` has
    provisioned it — ADR-0038), plus keep codegraph/graphify current
    (ADR-0039): both are invoked fresh as a subprocess on every
    `repo.sync`, so their upgrade needs no daemon restart to take effect.

    Uses a persisted `self_update_source` override (ADR-0040) when the
    daemon config has one — written at `workgraph setup`/`daemon install`
    time from that checkout's own `git remote get-url origin` — instead of
    the hardcoded public default, which is wrong for a developer who
    installed from their own (possibly private/forked) checkout.
    """
    from workgraph.daemon import ensure_tool_path

    ensure_tool_path()  # launchd gives a minimal PATH: find uv and codegraph
    _note_development_copy()
    label = _daemon_label()
    config, _config_path = load_daemon_cli_config(args.config, platform=get_platform())
    install_cmd = (
        ["uv", "tool", "install", "--force", config.self_update_source]
        if config.self_update_source
        else None
    )
    from workgraph.daemon import SelfUpdateResult, local_install_is_newer

    newer = local_install_is_newer()
    if newer:
        # Keep the local build; the checkout's git hooks reinstall it on each
        # commit, pull and push. Push to let the remote catch up.
        result = SelfUpdateResult(
            updated=False,
            previous_version=__version__,
            new_version=__version__,
            detail=f"self-update skipped: {newer}; push it, and the git hooks "
            "keep this install current meanwhile",
        )
    else:
        result = check_and_apply_self_update(label=label, install_cmd=install_cmd)
    print(f"previous_version={result.previous_version}")
    new_version_disp = result.new_version if result.new_version is not None else "-"
    print(f"new_version={new_version_disp}")
    print(f"updated={result.updated}")
    print(f"restarted={result.restarted}")
    print(result.detail)

    tool_results = update_external_tools()
    for tool_result in tool_results:
        prev = tool_result.previous_version or "-"
        new = tool_result.new_version or "-"
        print(
            f"{tool_result.tool_name}: ok={tool_result.ok} "
            f"version={prev}->{new} {tool_result.detail}"
        )

    # ADR-0041: a new codegraph/graphify release can change the on-disk index
    # format or extraction output, so rebuild every existing index from
    # scratch — but only after a real version change (or on explicit request).
    force = bool(getattr(args, "force_reindex", False))
    tools_to_reindex = [r.tool_name for r in tool_results if force or r.version_changed]
    if tools_to_reindex:
        if getattr(args, "foreground", False):
            _run_reindex(config, tools_to_reindex)
        else:
            _start_background_reindex(config, tools_to_reindex, args.config)

    _update_agent_hub()

    # `new_version is not None` means the workgraph install command ran and
    # produced a confirmable read (whether it changed or not) — success
    # either way. `None` means that check itself could not complete (bad
    # exit, timeout, unreadable version) — worth a nonzero exit. A tool's
    # own upgrade failing (offline, not installed) is logged but does not
    # affect this exit code — it's independent, best-effort maintenance,
    # not the thing this command exists to guarantee.
    return 0 if result.new_version is not None else 1


if __name__ == "__main__":  # pragma: no cover
    from workgraph.stackdump import dump_stack_on_signal

    dump_stack_on_signal()  # `python -m workgraph` (the pack writer, jobs)
    sys.exit(main())
