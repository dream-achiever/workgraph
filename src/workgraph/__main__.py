# SPDX-License-Identifier: Apache-2.0
"""CLI entrypoint for workgraph."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from workgraph import __version__
from workgraph.daemon import (
    DaemonState,
    install_launch_agent,
    load_daemon_cli_config,
    probe_status,
    provision_daemon_config,
    start_daemon,
    stop_daemon,
    uninstall_daemon,
)
from workgraph.framework import resolve_data_dir
from workgraph.instance import InstanceConflictError
from workgraph.log import configure_logging
from workgraph.platform import get_platform
from workgraph.watch import load_watch_config, prepare_watch_app


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser."""
    parser = argparse.ArgumentParser(
        prog="workgraph",
        description="Universal CodeGraph & Graphify synchronization daemon",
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

    daemon = sub.add_parser(
        "daemon",
        help="macOS LaunchAgent lifecycle (install/start/stop/status)",
    )
    daemon_sub = daemon.add_subparsers(dest="daemon_command", required=True)

    for name, help_text in (
        ("install", "Write LaunchAgent plist only (does not start)"),
        (
            "uninstall",
            "Unload LaunchAgent and remove all daemon state (data/logs/runtime)",
        ),
        ("start", "Bootstrap/start LaunchAgent (requires install)"),
        ("stop", "Bootout LaunchAgent so KeepAlive cannot restart it"),
        ("status", "Report not_running / running / stale (+ installed/loaded)"),
    ):
        p = daemon_sub.add_parser(name, help=help_text)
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
                load=bool(getattr(args, "load", False)),
            )
            print(f"installed LaunchAgent: {path}")
            print(f"config: {config_path}")
            if not getattr(args, "load", False):
                print("not started (run: workgraph daemon start)")
            return 0
        if cmd == "uninstall":
            had_plist, removed = uninstall_daemon(
                unload=not args.no_load,
                config_path=args.config,
                platform=get_platform(),
            )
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
            return 0
        if cmd == "start":
            start_daemon()
            print("started")
            return 0
        if cmd == "stop":
            config, status_config_path = load_daemon_cli_config(
                args.config,
                platform=get_platform(),
            )
            data_dir = resolve_data_dir(config, get_platform())
            stop_daemon(data_dir)
            print("stopped")
            return 0
        if cmd == "status":
            config, status_config_path = load_daemon_cli_config(
                args.config,
                platform=get_platform(),
            )
            data_dir = resolve_data_dir(config, get_platform())
            status = probe_status(data_dir, config_path=status_config_path)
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
    except (RuntimeError, FileNotFoundError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"unknown daemon command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
