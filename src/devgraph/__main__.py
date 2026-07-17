# SPDX-License-Identifier: Apache-2.0
"""CLI entrypoint for DevGraph."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from devgraph import __version__
from devgraph.daemon import (
    DaemonState,
    install_launch_agent,
    probe_status,
    provision_daemon_config,
    start_daemon,
    stop_daemon,
    uninstall_launch_agent,
)
from devgraph.framework import resolve_data_dir
from devgraph.instance import InstanceConflictError
from devgraph.log import configure_logging
from devgraph.platform import get_platform
from devgraph.watch import load_watch_config, prepare_watch_app


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser."""
    parser = argparse.ArgumentParser(
        prog="devgraph",
        description="Universal CodeGraph & Graphify synchronization daemon",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("version", help="Print the DevGraph version and exit")

    watch = sub.add_parser(
        "watch",
        help="Foreground/watch loop: discover, watch git state, sync plugins",
    )
    watch.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config (default: ./.devgraph.toml if present)",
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

    daemon = sub.add_parser(
        "daemon",
        help="macOS LaunchAgent lifecycle (install/start/stop/status)",
    )
    daemon_sub = daemon.add_subparsers(dest="daemon_command", required=True)

    for name, help_text in (
        ("install", "Install LaunchAgent (RunAtLoad + KeepAlive)"),
        ("uninstall", "Unload and remove LaunchAgent"),
        ("start", "Start via launchctl (requires install)"),
        ("stop", "Stop via launchctl or SIGTERM to lock pid"),
        ("status", "Report not_running / running / stale"),
    ):
        p = daemon_sub.add_parser(name, help=help_text)
        if name != "uninstall":
            p.add_argument(
                "--config",
                type=Path,
                default=None,
                help="Path to TOML config (default: ./.devgraph.toml if present)",
            )
        if name in {"install", "uninstall"}:
            p.add_argument(
                "--no-load",
                action="store_true",
                help="Write/remove plist only; do not bootstrap/bootout",
            )

    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI. Returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None or args.command == "version":
        print(__version__)
        return 0

    if args.command == "watch":
        return _cmd_watch(args)

    if args.command == "daemon":
        return _cmd_daemon(args)

    print(f"unknown command: {args.command}", file=sys.stderr)
    return 2


def _cmd_watch(args: argparse.Namespace) -> int:
    config = load_watch_config(args.config)
    if args.log_level:
        config = replace(
            config,
            logging=replace(config.logging, level=str(args.log_level)),
        )
    # Force logging so --log-level applies even when container configures later.
    configure_logging(config.logging, force=True)
    try:
        app = prepare_watch_app(config=config, configure_logs=False)
    except InstanceConflictError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.once:
        return app.run_once()
    return app.run()


def _cmd_daemon(args: argparse.Namespace) -> int:
    cmd = args.daemon_command
    try:
        if cmd == "install":
            config, config_path = provision_daemon_config(
                args.config,
                platform=get_platform(),
            )
            path = install_launch_agent(
                config,
                config_path=config_path,
                load=not args.no_load,
            )
            print(f"installed LaunchAgent: {path}")
            print(f"config: {config_path}")
            return 0
        if cmd == "uninstall":
            uninstall_launch_agent(unload=not args.no_load)
            print("uninstalled LaunchAgent")
            return 0
        if cmd == "start":
            start_daemon()
            print("started (launchctl kickstart)")
            return 0
        if cmd == "stop":
            config = load_watch_config(args.config)
            data_dir = resolve_data_dir(config, get_platform())
            stop_daemon(data_dir)
            print("stop requested")
            return 0
        if cmd == "status":
            config = load_watch_config(args.config)
            data_dir = resolve_data_dir(config, get_platform())
            status = probe_status(data_dir)
            print(f"state={status.state}")
            print(f"data_dir={status.data_dir}")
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
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"unknown daemon command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
