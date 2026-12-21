# SPDX-License-Identifier: Apache-2.0
"""The `workgraph doctor`, `jobs`, `stats` and `setup` commands

Split out of :mod:`workgraph.__main__` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``__main__.X`` reaches this code too."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any, cast

from workgraph.daemon import (
    LAUNCH_AGENT_LABEL,
    UPDATE_LAUNCH_AGENT_LABEL,
    DaemonState,
    DaemonStatus,
)
from workgraph.db import Database, JobStore, Migrator
from workgraph.doctor import DoctorReport, SurfaceReport
from workgraph.stats import ToolCallLogStore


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
    base = _base()._daemon_label()
    if base == LAUNCH_AGENT_LABEL:
        return UPDATE_LAUNCH_AGENT_LABEL
    return f"{base}.update"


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
        report: DoctorReport = _base().run_doctor(
            config_path=args.config,
            probe_daemon=not args.no_daemon_status,
        )
    except (RuntimeError, FileNotFoundError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    for surface in report.surfaces:
        _base()._print_surface_report(surface)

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

    config, _config_path = _base().load_daemon_cli_config(
        args.config, platform=_base().get_platform()
    )
    data_dir = _base().resolve_data_dir(config, _base().get_platform())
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
    config = _base().load_watch_config(args.config)
    data_dir = _base().resolve_data_dir(config, _base().get_platform())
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
    status = _base().probe_status(data_dir, config_path=config_path, label=label)
    while time.monotonic() < deadline:
        if status.state == DaemonState.RUNNING and status.responsive:
            return cast(DaemonStatus, status)
        time.sleep(poll)
        status = _base().probe_status(data_dir, config_path=config_path, label=label)
    return cast(DaemonStatus, status)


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
    label = _base()._daemon_label()
    update_label = _base()._update_daemon_label()
    plat = _base().get_platform()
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

    config, config_path = _base().provision_daemon_config(
        args.config,
        platform=plat,
        self_update_source=_base().resolve_self_update_source(),
    )
    _base().install_launch_agent(
        config, config_path=config_path, load=False, label=label
    )
    _base().start_daemon(label=label)
    _base().install_update_checker_launch_agent(
        platform=plat, label=update_label, load=True
    )

    data_dir = _base().resolve_data_dir(config, plat)
    status = _base()._wait_daemon_responsive(
        data_dir, config_path=config_path, label=label
    )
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


def _base() -> Any:
    from workgraph import __main__ as base

    return base
