# SPDX-License-Identifier: Apache-2.0
"""CLI entrypoint for workgraph."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

from workgraph import __version__
from workgraph import state as _state
from workgraph.config import AppConfig as AppConfig
from workgraph.daemon import LAUNCH_AGENT_LABEL as LAUNCH_AGENT_LABEL
from workgraph.daemon import REINDEX_LOG_FILENAME as REINDEX_LOG_FILENAME
from workgraph.daemon import UPDATE_LAUNCH_AGENT_LABEL as UPDATE_LAUNCH_AGENT_LABEL
from workgraph.daemon import DaemonState as DaemonState
from workgraph.daemon import DaemonStatus as DaemonStatus
from workgraph.daemon import ReindexResult as ReindexResult
from workgraph.daemon import check_and_apply_self_update as check_and_apply_self_update
from workgraph.daemon import install_launch_agent as install_launch_agent
from workgraph.daemon import (
    install_update_checker_launch_agent as install_update_checker_launch_agent,
)
from workgraph.daemon import launch_agent_installed as launch_agent_installed
from workgraph.daemon import load_daemon_cli_config as load_daemon_cli_config
from workgraph.daemon import probe_status as probe_status
from workgraph.daemon import provision_daemon_config as provision_daemon_config
from workgraph.daemon import reindex_pid_path as reindex_pid_path
from workgraph.daemon import reindex_repos as reindex_repos
from workgraph.daemon import resolve_self_update_source as resolve_self_update_source
from workgraph.daemon import running_reindex_pid as running_reindex_pid
from workgraph.daemon import spawn_background_reindex as spawn_background_reindex
from workgraph.daemon import start_daemon as start_daemon
from workgraph.daemon import stop_daemon as stop_daemon
from workgraph.daemon import uninstall_daemon as uninstall_daemon
from workgraph.daemon import uninstall_launch_agent as uninstall_launch_agent
from workgraph.daemon import update_external_tools as update_external_tools
from workgraph.db import Database, Migrator
from workgraph.db import JobStore as JobStore
from workgraph.discovery import EnvironmentStore, RepoGroupStore, RepoStore
from workgraph.discovery import RepoStatus as RepoStatus
from workgraph.discovery import (
    accept_environment_suggestion as accept_environment_suggestion,
)
from workgraph.discovery import accept_suggestion as accept_suggestion
from workgraph.discovery import (
    find_environment_suggestion as find_environment_suggestion,
)
from workgraph.discovery import find_suggestion as find_suggestion
from workgraph.discovery import repo_key_for_path as repo_key_for_path
from workgraph.discovery import suggest_environments as suggest_environments
from workgraph.discovery import suggest_groups as suggest_groups
from workgraph.doctor import DoctorReport as DoctorReport
from workgraph.doctor import SurfaceReport as SurfaceReport
from workgraph.doctor import inspect_data_dir as inspect_data_dir
from workgraph.doctor import run_doctor as run_doctor
from workgraph.framework import resolve_data_dir
from workgraph.graph.models import CrossRepoEdge
from workgraph.instance import InstanceConflictError as InstanceConflictError
from workgraph.instance import read_lock_pid as read_lock_pid
from workgraph.log import configure_logging as configure_logging
from workgraph.main_daemon import _cmd_daemon as _cmd_daemon
from workgraph.main_daemon import _cmd_daemon_install as _cmd_daemon_install
from workgraph.main_daemon import _cmd_daemon_restart as _cmd_daemon_restart
from workgraph.main_daemon import _cmd_daemon_start as _cmd_daemon_start
from workgraph.main_daemon import _cmd_daemon_status as _cmd_daemon_status
from workgraph.main_daemon import _cmd_daemon_stop as _cmd_daemon_stop
from workgraph.main_daemon import _cmd_daemon_uninstall as _cmd_daemon_uninstall
from workgraph.main_daemon import _cmd_watch as _cmd_watch
from workgraph.main_ops import _cmd_doctor as _cmd_doctor
from workgraph.main_ops import _cmd_jobs as _cmd_jobs
from workgraph.main_ops import _cmd_setup as _cmd_setup
from workgraph.main_ops import _cmd_stats as _cmd_stats
from workgraph.main_ops import _daemon_label as _daemon_label
from workgraph.main_ops import _print_surface_report as _print_surface_report
from workgraph.main_ops import _update_daemon_label as _update_daemon_label
from workgraph.main_ops import _wait_daemon_responsive as _wait_daemon_responsive
from workgraph.main_parser import _DAEMON_VERBS as _DAEMON_VERBS
from workgraph.main_parser import _add_daemon_verb_args as _add_daemon_verb_args
from workgraph.main_parser import build_parser as build_parser
from workgraph.main_repos import _cmd_repos as _cmd_repos
from workgraph.main_repos import _cmd_repos_environment as _cmd_repos_environment
from workgraph.main_repos import (
    _cmd_repos_environment_expect as _cmd_repos_environment_expect,
)
from workgraph.main_repos import (
    _cmd_repos_environment_status as _cmd_repos_environment_status,
)
from workgraph.main_repos import _cmd_repos_health as _cmd_repos_health
from workgraph.main_repos import _cmd_worktree as _cmd_worktree
from workgraph.main_repos import _cmd_worktree_check_newer as _cmd_worktree_check_newer
from workgraph.main_repos import _cmd_worktree_pin_from as _cmd_worktree_pin_from
from workgraph.main_update import _active_repo_paths as _active_repo_paths
from workgraph.main_update import _cmd_reindex as _cmd_reindex
from workgraph.main_update import _cmd_update as _cmd_update
from workgraph.main_update import _installed_tool_version as _installed_tool_version
from workgraph.main_update import _note_development_copy as _note_development_copy
from workgraph.main_update import _run_reindex as _run_reindex
from workgraph.main_update import _start_background_reindex as _start_background_reindex
from workgraph.main_update import _update_agent_hub as _update_agent_hub
from workgraph.platform import get_platform
from workgraph.plugins.resolve import ToolNotFoundError as ToolNotFoundError
from workgraph.stats import ToolCallLogStore as ToolCallLogStore
from workgraph.watch import load_watch_config
from workgraph.watch import prepare_watch_app as prepare_watch_app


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


if __name__ == "__main__":  # pragma: no cover
    from workgraph.stackdump import dump_stack_on_signal

    dump_stack_on_signal()  # `python -m workgraph` (the pack writer, jobs)
    sys.exit(main())
