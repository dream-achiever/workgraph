# SPDX-License-Identifier: Apache-2.0
"""The `workgraph reindex` and `update` commands: forced reindex, self-update and
the agent hub refresh

Split out of :mod:`workgraph.__main__` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``__main__.X`` reaches this code too."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any

from workgraph import __version__
from workgraph import report as _report
from workgraph.config import AppConfig
from workgraph.daemon import (
    REINDEX_LOG_FILENAME,
    ReindexResult,
    reindex_pid_path,
)
from workgraph.db import Database, Migrator
from workgraph.discovery import (
    RepoStatus,
    RepoStore,
)
from workgraph.instance import read_lock_pid
from workgraph.state import write_text_atomic


def _active_repo_paths(config: AppConfig) -> list[Path]:
    """Paths of every ACTIVE repo the watch daemon has discovered (ADR-0041).

    Never raises: an unreadable data dir yields an empty list, so a reindex
    problem can never break the self-update check this command exists for.
    """
    try:
        data_dir = _base().resolve_data_dir(config, _base().get_platform())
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
    repo_paths = _base()._active_repo_paths(config)
    print(f"reindex: {len(repo_paths)} active repos; tools={tools}", flush=True)
    failures = 0
    for tool_name in tools:
        started = time.monotonic()

        def _progress(r: ReindexResult) -> None:
            status = "ok" if r.ok else f"FAILED {r.detail}"
            print(f"  {r.tool_name} {r.repo_path}: {status}", flush=True)

        reindexed = _base().reindex_repos(tool_name, repo_paths, on_result=_progress)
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
    platform = _base().get_platform()
    data_dir = _base().resolve_data_dir(config, platform)
    running = _base().running_reindex_pid(data_dir)
    if running is not None:
        print(f"reindex: already running (pid {running}); not starting another")
        return
    log_path = platform.default_paths().log_dir / REINDEX_LOG_FILENAME
    try:
        pid = _base().spawn_background_reindex(
            tools, log_path=log_path, config_path=config_path
        )
    except OSError as exc:
        print(f"reindex: could not start background job: {exc}", file=sys.stderr)
        return
    print(f"reindex: started in background (pid {pid}) tools={tools}")
    print(f"reindex: follow progress with: tail -f {log_path}")


def _cmd_reindex(args: argparse.Namespace) -> int:
    """`workgraph reindex`: one rebuild at a time, guarded by a pidfile."""
    config, _config_path = _base().load_daemon_cli_config(
        args.config, platform=_base().get_platform()
    )
    data_dir = _base().resolve_data_dir(config, _base().get_platform())
    running = _base().running_reindex_pid(data_dir)
    if running is not None:
        print(f"reindex: already running (pid {running}); exiting")
        return 0
    pid_path = reindex_pid_path(data_dir)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(pid_path, f"{os.getpid()}\n")
    print(f"=== reindex started {time.strftime('%Y-%m-%d %H:%M:%S')} ===", flush=True)
    try:
        failures = _base()._run_reindex(config, list(args.tools))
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
    found = _base()._installed_tool_version()
    if found:
        print(f"note: installed tool {found[0]} is {found[1]}; this update "
              "updates it (run `deactivate` to use it in this shell)")  # fmt: skip


def _restore_watch_agent(config: AppConfig, config_path: Path | None) -> None:
    """Install the watch LaunchAgent again when only it is gone (ADR-0114).

    `workgraph setup` installs the watch and the update agent together and
    `workgraph uninstall` removes both, so the update agent without the watch
    agent means its plist was lost. Nothing indexed any repo from then on, and
    nothing said so. `workgraph stop` keeps the plist, so a daemon stopped on
    purpose stays stopped. Best-effort: never fails the update."""
    base = _base()
    label = base._daemon_label()
    if (
        base.get_platform().name != "darwin"
        or base.launch_agent_installed(label=label)
        or not base.launch_agent_installed(label=base._update_daemon_label())
    ):
        return
    try:
        if config_path is None:
            config, config_path = base.provision_daemon_config(
                None, platform=base.get_platform()
            )
        base.install_launch_agent(config, config_path=config_path, label=label)
        base.start_daemon(label=label)
    except Exception as exc:  # maintenance must not fail the update itself
        _report.exception("workgraph", "_restore_watch_agent", exc)
        print(f"watch daemon: missing and could not be restored: {exc}")
        return
    print("watch daemon: its LaunchAgent was missing; installed and started again")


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
    _base()._note_development_copy()
    label = _base()._daemon_label()
    config, config_path = _base().load_daemon_cli_config(
        args.config, platform=_base().get_platform()
    )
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
        result = _base().check_and_apply_self_update(
            label=label, install_cmd=install_cmd
        )
    print(f"previous_version={result.previous_version}")
    new_version_disp = result.new_version if result.new_version is not None else "-"
    print(f"new_version={new_version_disp}")
    print(f"updated={result.updated}")
    print(f"restarted={result.restarted}")
    print(result.detail)

    tool_results = _base().update_external_tools()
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
            _base()._run_reindex(config, tools_to_reindex)
        else:
            _base()._start_background_reindex(config, tools_to_reindex, args.config)

    _base()._update_agent_hub()
    _restore_watch_agent(config, config_path)

    # `new_version is not None` means the workgraph install command ran and
    # produced a confirmable read (whether it changed or not) — success
    # either way. `None` means that check itself could not complete (bad
    # exit, timeout, unreadable version) — worth a nonzero exit. A tool's
    # own upgrade failing (offline, not installed) is logged but does not
    # affect this exit code — it's independent, best-effort maintenance,
    # not the thing this command exists to guarantee.
    return 0 if result.new_version is not None else 1


def _base() -> Any:
    from workgraph import __main__ as base

    return base
