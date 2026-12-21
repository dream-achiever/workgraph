# SPDX-License-Identifier: Apache-2.0
"""The `workgraph watch` and daemon lifecycle commands: install, uninstall, start,
stop, restart, status

Split out of :mod:`workgraph.__main__` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``__main__.X`` reaches this code too."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import replace
from typing import Any, cast

from workgraph.daemon import (
    DaemonState,
)
from workgraph.instance import InstanceConflictError
from workgraph.plugins.resolve import ToolNotFoundError


def _cmd_watch(args: argparse.Namespace) -> int:
    config = _base().load_watch_config(args.config)
    if args.log_level:
        config = replace(
            config,
            logging=replace(config.logging, level=str(args.log_level)),
        )
    background = bool(getattr(args, "background", False))
    # Force logging so --log-level applies even when container configures later.
    _base().configure_logging(config.logging, force=True, background=background)
    try:
        app = _base().prepare_watch_app(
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
        return cast(int, app.run_once())
    from workgraph import featurelog

    # the daemon runs until launchd or a self-install restarts it (often
    # SIGKILL): its missing end line is that restart, not a stall
    # (2026-12-17 07:38 "watch: stalled" after a reinstall)
    featurelog.serving()
    return cast(int, app.run())


def _cmd_daemon_install(args: argparse.Namespace) -> int:
    label = _base()._daemon_label()
    config, config_path = _base().provision_daemon_config(
        args.config,
        platform=_base().get_platform(),
        self_update_source=_base().resolve_self_update_source(),
    )
    path = _base().install_launch_agent(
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


def _cmd_daemon_uninstall(args: argparse.Namespace) -> int:
    label = _base()._daemon_label()
    config, _config_path = _base().load_daemon_cli_config(
        args.config,
        platform=_base().get_platform(),
    )
    data_dir = _base().resolve_data_dir(config, _base().get_platform())
    health = _base().inspect_data_dir(data_dir)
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
                backup = _base().backup_database(data_dir)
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
    had_plist, removed = _base().uninstall_daemon(
        unload=not args.no_load,
        config_path=args.config,
        platform=_base().get_platform(),
        label=label,
    )

    # Also remove the update-checker LaunchAgent (ADR-0038), if present.
    # No accumulated state to protect here (unlike the watch daemon's
    # data_dir above) — it's just a plist, so no --confirm gate needed.
    update_label = _base()._update_daemon_label()
    had_update_plist = _base().launch_agent_installed(label=update_label)
    _base().uninstall_launch_agent(unload=not args.no_load, label=update_label)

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
    label = _base()._daemon_label()
    _base().start_daemon(label=label)
    print("started")
    return 0


def _cmd_daemon_stop(args: argparse.Namespace) -> int:
    label = _base()._daemon_label()
    config, _config_path = _base().load_daemon_cli_config(
        args.config,
        platform=_base().get_platform(),
    )
    data_dir = _base().resolve_data_dir(config, _base().get_platform())
    _base().stop_daemon(data_dir, label=label)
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
    label = _base()._daemon_label()
    config, _config_path = _base().load_daemon_cli_config(
        args.config,
        platform=_base().get_platform(),
    )
    data_dir = _base().resolve_data_dir(config, _base().get_platform())
    _base().stop_daemon(data_dir, label=label)
    _base().start_daemon(label=label)
    print("restarted")
    return 0


def _cmd_daemon_status(args: argparse.Namespace) -> int:
    label = _base()._daemon_label()
    config, status_config_path = _base().load_daemon_cli_config(
        args.config,
        platform=_base().get_platform(),
    )
    data_dir = _base().resolve_data_dir(config, _base().get_platform())
    status = _base().probe_status(data_dir, config_path=status_config_path, label=label)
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
# `workgraph.__main__.main()` (top-level `workgraph <verb>` aliases) — same
# function objects, so the two surfaces cannot diverge in behavior (see
# _DAEMON_VERBS).
_DAEMON_DISPATCH: dict[str, Callable[[argparse.Namespace], int]] = {
    "install": _cmd_daemon_install,
    "uninstall": _cmd_daemon_uninstall,
    "start": _cmd_daemon_start,
    "stop": _cmd_daemon_stop,
    "restart": _cmd_daemon_restart,
    "status": _cmd_daemon_status,
}


def _cmd_daemon(args: argparse.Namespace) -> int:
    cmd = args.daemon_command
    fn = _base()._DAEMON_DISPATCH.get(cmd)
    if fn is None:
        print(f"unknown daemon command: {cmd}", file=sys.stderr)
        return 2
    return cast(int, _base()._run_daemon_cmd(fn, args))


def _base() -> Any:
    from workgraph import __main__ as base

    return base
