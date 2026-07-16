# SPDX-License-Identifier: Apache-2.0
"""macOS daemon lifecycle: LaunchAgent + status probe (M4a)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from string import Template

from devgraph.config import AppConfig
from devgraph.framework import resolve_data_dir
from devgraph.instance import lock_path_for, pid_is_alive, read_lock_pid
from devgraph.ipc import ipc_path_for, ping_request, send_request
from devgraph.log import get_logger
from devgraph.platform import Platform, get_platform

logger = get_logger(__name__)

LAUNCH_AGENT_LABEL = "com.devgraph.watch"
PLIST_FILENAME = f"{LAUNCH_AGENT_LABEL}.plist"


class DaemonState(StrEnum):
    """Three-way status for ``devgraph daemon status``."""

    NOT_RUNNING = "not_running"
    RUNNING = "running"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class DaemonStatus:
    """Structured daemon status probe result."""

    state: DaemonState
    data_dir: Path
    lock_path: Path
    socket_path: Path
    pid: int | None
    responsive: bool
    detail: str


_PLIST_TEMPLATE = Template(
    """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" \
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${label}</string>
  <key>ProgramArguments</key>
  <array>
${program_args}
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ProcessType</key>
  <string>Background</string>
  <key>StandardOutPath</key>
  <string>${stdout_path}</string>
  <key>StandardErrorPath</key>
  <string>${stderr_path}</string>
  <key>WorkingDirectory</key>
  <string>${workdir}</string>
</dict>
</plist>
"""
)


def launch_agents_dir(home: Path | None = None) -> Path:
    """``~/Library/LaunchAgents``."""
    h = home or Path.home()
    return h / "Library" / "LaunchAgents"


def plist_path(home: Path | None = None) -> Path:
    """Installed LaunchAgent plist path."""
    return launch_agents_dir(home) / PLIST_FILENAME


def render_plist(
    *,
    program_argv: list[str],
    stdout_path: Path,
    stderr_path: Path,
    workdir: Path,
    label: str = LAUNCH_AGENT_LABEL,
) -> str:
    """Render a LaunchAgent plist for ``devgraph watch``."""
    args_xml = "\n".join(f"    <string>{_xml_escape(a)}</string>" for a in program_argv)
    return _PLIST_TEMPLATE.substitute(
        label=_xml_escape(label),
        program_args=args_xml,
        stdout_path=_xml_escape(str(stdout_path)),
        stderr_path=_xml_escape(str(stderr_path)),
        workdir=_xml_escape(str(workdir)),
    )


def _xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def watch_program_argv(config_path: Path | None) -> list[str]:
    """Build ProgramArguments for the LaunchAgent."""
    exe = shutil.which("devgraph")
    argv = [exe, "watch"] if exe else [sys.executable, "-m", "devgraph", "watch"]
    if config_path is not None:
        argv.extend(["--config", str(config_path.expanduser().resolve())])
    return argv


def probe_status(
    data_dir: Path,
    *,
    ping_timeout: float = 2.0,
) -> DaemonStatus:
    """Classify not_running / running (responsive) / stale."""
    data = data_dir.expanduser().resolve()
    lock = lock_path_for(data)
    sock = ipc_path_for(data)
    pid = read_lock_pid(lock) if lock.is_file() else None

    if pid is None and not lock.is_file():
        return DaemonStatus(
            state=DaemonState.NOT_RUNNING,
            data_dir=data,
            lock_path=lock,
            socket_path=sock,
            pid=None,
            responsive=False,
            detail="no instance lock",
        )

    if pid is None:
        return DaemonStatus(
            state=DaemonState.STALE,
            data_dir=data,
            lock_path=lock,
            socket_path=sock,
            pid=None,
            responsive=False,
            detail="lock file present but pid unreadable",
        )

    if not pid_is_alive(pid):
        return DaemonStatus(
            state=DaemonState.STALE,
            data_dir=data,
            lock_path=lock,
            socket_path=sock,
            pid=pid,
            responsive=False,
            detail=f"pid {pid} is not running (stale lock)",
        )

    if not sock.exists():
        return DaemonStatus(
            state=DaemonState.RUNNING,
            data_dir=data,
            lock_path=lock,
            socket_path=sock,
            pid=pid,
            responsive=False,
            detail=f"pid {pid} alive but IPC socket missing",
        )

    try:
        resp = send_request(sock, ping_request(), timeout=ping_timeout)
        ok = bool(resp.get("ok"))
    except OSError as exc:
        return DaemonStatus(
            state=DaemonState.RUNNING,
            data_dir=data,
            lock_path=lock,
            socket_path=sock,
            pid=pid,
            responsive=False,
            detail=f"pid {pid} alive but IPC ping failed: {exc}",
        )

    if ok:
        return DaemonStatus(
            state=DaemonState.RUNNING,
            data_dir=data,
            lock_path=lock,
            socket_path=sock,
            pid=pid,
            responsive=True,
            detail=f"pid {pid} responsive",
        )
    return DaemonStatus(
        state=DaemonState.RUNNING,
        data_dir=data,
        lock_path=lock,
        socket_path=sock,
        pid=pid,
        responsive=False,
        detail=f"pid {pid} answered but ok=false: {resp}",
    )


def install_launch_agent(
    config: AppConfig,
    *,
    config_path: Path | None,
    platform: Platform | None = None,
    home: Path | None = None,
    load: bool = True,
) -> Path:
    """Write LaunchAgent plist and optionally bootstrap it (darwin only)."""
    plat = platform or get_platform()
    if plat.name != "darwin":
        raise RuntimeError(
            f"LaunchAgent install is macOS-only (this platform is {plat.name!r})"
        )
    paths = plat.default_paths()
    data_dir = resolve_data_dir(config, plat)
    paths.log_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    agents = launch_agents_dir(home)
    agents.mkdir(parents=True, exist_ok=True)
    dest = plist_path(home)
    argv = watch_program_argv(config_path)
    workdir = (
        config_path.expanduser().resolve().parent
        if config_path is not None
        else Path.home()
    )
    dest.write_text(
        render_plist(
            program_argv=argv,
            stdout_path=paths.log_dir / "watch.out.log",
            stderr_path=paths.log_dir / "watch.err.log",
            workdir=workdir,
        ),
        encoding="utf-8",
    )
    logger.info("wrote LaunchAgent %s", dest)
    if load:
        _launchctl_bootstrap(dest)
    return dest


def uninstall_launch_agent(
    *,
    home: Path | None = None,
    unload: bool = True,
) -> None:
    """Bootout and remove the LaunchAgent plist (darwin)."""
    if get_platform().name != "darwin":
        raise RuntimeError("LaunchAgent uninstall is macOS-only")
    dest = plist_path(home)
    if unload and dest.is_file():
        _launchctl_bootout()
    if dest.is_file():
        dest.unlink()
        logger.info("removed LaunchAgent %s", dest)


def start_daemon(*, home: Path | None = None) -> None:
    """Start via launchctl when installed; otherwise raise with guidance."""
    dest = plist_path(home)
    if not dest.is_file():
        raise RuntimeError(
            "LaunchAgent not installed. Run `devgraph daemon install` "
            "(or use `devgraph watch` in the foreground)."
        )
    _launchctl_kickstart()


def stop_daemon(
    data_dir: Path,
    *,
    home: Path | None = None,
) -> None:
    """Stop via launchctl if installed; else SIGTERM the lock pid."""
    dest = plist_path(home)
    if dest.is_file() and get_platform().name == "darwin":
        _launchctl_kill()
        return
    status = probe_status(data_dir)
    if status.state == DaemonState.NOT_RUNNING:
        logger.info("daemon already not running")
        return
    if status.pid is not None and pid_is_alive(status.pid):
        os.kill(status.pid, 15)  # SIGTERM — same path as launchd stop
        logger.info("sent SIGTERM to pid %s", status.pid)
        return
    if status.state == DaemonState.STALE:
        lock = lock_path_for(data_dir)
        lock.unlink(missing_ok=True)
        sock = ipc_path_for(data_dir)
        sock.unlink(missing_ok=True)
        logger.info("cleared stale lock at %s", lock)


def _gui_domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl_bootstrap(plist: Path) -> None:
    domain = _gui_domain()
    # bootout first so reinstall is idempotent
    subprocess.run(
        ["launchctl", "bootout", f"{domain}/{LAUNCH_AGENT_LABEL}"],
        check=False,
        capture_output=True,
        text=True,
    )
    result = subprocess.run(
        ["launchctl", "bootstrap", domain, str(plist)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"launchctl bootstrap failed: {result.stderr or result.stdout}"
        )


def _launchctl_bootout() -> None:
    subprocess.run(
        ["launchctl", "bootout", f"{_gui_domain()}/{LAUNCH_AGENT_LABEL}"],
        check=False,
        capture_output=True,
        text=True,
    )


def _launchctl_kickstart() -> None:
    result = subprocess.run(
        [
            "launchctl",
            "kickstart",
            "-k",
            f"{_gui_domain()}/{LAUNCH_AGENT_LABEL}",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"launchctl kickstart failed: {result.stderr or result.stdout}"
        )


def _launchctl_kill() -> None:
    result = subprocess.run(
        [
            "launchctl",
            "kill",
            "SIGTERM",
            f"{_gui_domain()}/{LAUNCH_AGENT_LABEL}",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        # Fall back to bootout stop semantics
        _launchctl_bootout()
