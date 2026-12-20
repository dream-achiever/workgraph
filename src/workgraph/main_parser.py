# SPDX-License-Identifier: Apache-2.0
"""The argparse tree of the `workgraph` command

Split out of :mod:`workgraph.__main__` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``__main__.X`` reaches this code too."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from workgraph import __version__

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
        _base()._add_daemon_verb_args(p, name)

    # Top-level convenience aliases: `workgraph install` == `workgraph daemon
    # install`, etc. Same underlying dispatch functions (see main()) — no
    # behavior duplicated, just a shorter surface matching product language.
    for name, help_text in _DAEMON_VERBS:
        p = sub.add_parser(name, help=f"{help_text} (same as `daemon {name}`)")
        _base()._add_daemon_verb_args(p, name)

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


def _base() -> Any:
    from workgraph import __main__ as base

    return base
