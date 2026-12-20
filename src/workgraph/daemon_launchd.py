# SPDX-License-Identifier: Apache-2.0
"""The watch daemon's LaunchAgent: render the plist, install, uninstall, start,
stop and the launchctl calls

Split out of :mod:`workgraph.daemon` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``daemon.X`` reaches this code too."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from string import Template
from typing import Any, cast

from workgraph.config import AppConfig
from workgraph.daemon_labels import LAUNCH_AGENT_LABEL
from workgraph.framework import resolve_data_dir
from workgraph.instance import lock_path_for
from workgraph.ipc import ipc_path_for
from workgraph.platform import Platform, PlatformPaths
from workgraph.state import write_text_atomic

_PLIST_TEMPLATE = Template("""<?xml version="1.0" encoding="UTF-8"?>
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
${schedule_keys}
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
""")


def render_plist(
    *,
    program_argv: list[str],
    stdout_path: Path,
    stderr_path: Path,
    workdir: Path,
    label: str = LAUNCH_AGENT_LABEL,
    keep_alive: bool = True,
    run_at_load: bool = True,
    start_interval_seconds: int | None = None,
    start_calendar_minute: int | None = None,
    watch_paths: list[Path] | None = None,
    environment: dict[str, str] | None = None,
) -> str:
    """Render a LaunchAgent plist.

    ``watch_paths`` (``WatchPaths``) makes launchd also start the job when
    any of those files change, and ``environment`` (``EnvironmentVariables``)
    sets the job's environment, e.g. an explicit ``PATH`` (ADR-0042's agent
    hub sync job). Both default to ``None``, which renders exactly the
    pre-ADR-0042 plist.

    Default shape (``keep_alive=True``, ``run_at_load=True``,
    ``start_interval_seconds=None``) is unchanged: the long-running
    ``workgraph watch`` daemon, restarted by launchd whenever it exits.

    ``keep_alive=False`` + ``start_interval_seconds=<n>`` renders the other
    shape this project uses (ADR-0038): a periodic one-shot job (e.g.
    ``workgraph update``) that launchd runs every ``n`` seconds and lets
    exit normally — ``KeepAlive`` would be wrong here (it means "keep this
    process running forever", not "run it periodically").
    """
    args_xml = "\n".join(
        f"    <string>{_base()._xml_escape(a)}</string>" for a in program_argv
    )
    schedule_lines: list[str] = []
    if run_at_load:
        schedule_lines.append("  <key>RunAtLoad</key>\n  <true/>")
    if keep_alive:
        schedule_lines.append("  <key>KeepAlive</key>\n  <true/>")
    if start_calendar_minute is not None:
        # Calendar slots survive sleep: launchd runs a missed slot at the next
        # wake. StartInterval counts awake time only, so a laptop that sleeps
        # overnight can go most of a day without a run.
        schedule_lines.append(
            "  <key>StartCalendarInterval</key>\n  <dict>\n"
            "    <key>Minute</key>\n"
            f"    <integer>{int(start_calendar_minute)}</integer>\n"
            "  </dict>"
        )
    if start_interval_seconds is not None:
        schedule_lines.append(
            f"  <key>StartInterval</key>\n  <integer>{start_interval_seconds}</integer>"
        )
    if watch_paths:
        items = "\n".join(
            f"    <string>{_base()._xml_escape(str(p))}</string>" for p in watch_paths
        )
        schedule_lines.append(
            f"  <key>WatchPaths</key>\n  <array>\n{items}\n  </array>"
        )
    if environment:
        items = "\n".join(
            f"    <key>{_base()._xml_escape(k)}</key>\n"
            f"    <string>{_base()._xml_escape(v)}</string>"
            for k, v in environment.items()
        )
        schedule_lines.append(
            f"  <key>EnvironmentVariables</key>\n  <dict>\n{items}\n  </dict>"
        )
    return _PLIST_TEMPLATE.substitute(
        label=_base()._xml_escape(label),
        program_args=args_xml,
        schedule_keys="\n".join(schedule_lines),
        stdout_path=_base()._xml_escape(str(stdout_path)),
        stderr_path=_base()._xml_escape(str(stderr_path)),
        workdir=_base()._xml_escape(str(workdir)),
    )


def _xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def install_launch_agent(
    config: AppConfig,
    *,
    config_path: Path,
    platform: Platform | None = None,
    home: Path | None = None,
    load: bool = False,
    label: str = LAUNCH_AGENT_LABEL,
) -> Path:
    """Write LaunchAgent plist; optionally bootstrap it (darwin only).

    Default ``load=False``: install only writes the plist. Use
    :func:`start_daemon` (or ``load=True``) to bootstrap into launchd.
    ``KeepAlive`` in the plist still protects against crashes once started.

    ``label`` defaults to the production LaunchAgent label
    (``com.workgraph.watch``). Tests that need to bootstrap/bootout a
    throwaway job without touching a real, possibly-running production
    daemon under that label should pass a distinct ``label``.
    """
    plat = platform or _base().get_platform()
    if plat.name != "darwin":
        raise RuntimeError(
            f"LaunchAgent install is macOS-only (this platform is {plat.name!r})"
        )
    resolved_config = config_path.expanduser().resolve()
    if not resolved_config.is_file():
        raise FileNotFoundError(
            f"daemon config missing: {resolved_config} "
            "(run provision_daemon_config / ensure_daemon_config first)"
        )

    paths = plat.default_paths()
    data_dir = resolve_data_dir(config, plat)
    paths.log_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    agents = _base().launch_agents_dir(home)
    agents.mkdir(parents=True, exist_ok=True)
    dest = _base().plist_path(home, label=label)
    argv = _base().watch_program_argv(resolved_config)
    program = Path(argv[0])
    if not program.is_file():
        raise RuntimeError(
            f"LaunchAgent program not found: {program}. "
            "Install workgraph into a stable environment "
            "(e.g. `uv tool install` / `pip install`) before "
            "`workgraph daemon install`, or ensure the active interpreter "
            "can run `python -m workgraph`."
        )
    # WorkingDirectory is unused for config lookup; keep it at data_dir.
    workdir = data_dir.expanduser().resolve()
    write_text_atomic(
        dest,
        _base().render_plist(
            program_argv=argv,
            stdout_path=paths.log_dir / "watch.out.log",
            stderr_path=paths.log_dir / "watch.err.log",
            workdir=workdir,
            label=label,
        ),
    )
    _base().logger.info(
        "wrote LaunchAgent %s with --config %s",
        dest,
        resolved_config,
    )
    if load:
        _base()._launchctl_bootstrap(dest, label=label)
    return cast(Path, dest)


def uninstall_launch_agent(
    *,
    home: Path | None = None,
    unload: bool = True,
    label: str = LAUNCH_AGENT_LABEL,
) -> None:
    """Bootout and remove the LaunchAgent plist (darwin). Idempotent."""
    if _base().get_platform().name != "darwin":
        raise RuntimeError("LaunchAgent uninstall is macOS-only")
    dest = _base().plist_path(home, label=label)
    if unload:
        _base()._launchctl_bootout(label=label)
    if dest.is_file():
        dest.unlink()
        _base().logger.info("removed LaunchAgent %s", dest)
    else:
        _base().logger.info("LaunchAgent plist already absent at %s", dest)


def _is_safe_daemon_state_dir(path: Path, *, platform_paths: PlatformPaths) -> bool:
    """True when ``path`` is a workgraph-owned state directory we may delete.

    Allows platform defaults plus custom ``data_dir`` values that still look like
    workgraph leaves (name ``workgraph`` / ``workgraph-*``, or Windows
    ``…/workgraph/{data,run,log}``). Refuses bare home or unrelated trees.
    """
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return False
    defaults = {
        platform_paths.data_dir.expanduser().resolve(),
        platform_paths.log_dir.expanduser().resolve(),
        platform_paths.runtime_dir.expanduser().resolve(),
    }
    if resolved in defaults:
        return True
    if resolved.name == "workgraph":
        return True
    if resolved.name.startswith("workgraph-"):
        return True
    return resolved.parent.name == "workgraph" and resolved.name in {
        "data",
        "run",
        "log",
    }


def remove_daemon_state_dirs(
    *,
    data_dir: Path | None = None,
    platform: Platform | None = None,
) -> list[Path]:
    """Delete workgraph data / log / runtime directories. Idempotent.

    Returns paths that were removed. Skips anything
    :func:`_is_safe_daemon_state_dir` rejects.
    """
    plat = platform or _base().get_platform()
    paths = plat.default_paths()
    candidates: set[Path] = {
        paths.data_dir,
        paths.log_dir,
        paths.runtime_dir,
    }
    # macOS: runtime is …/Caches/workgraph/run — clear the parent package dir too.
    if paths.runtime_dir.name == "run" and paths.runtime_dir.parent.name == "workgraph":
        candidates.add(paths.runtime_dir.parent)
    if data_dir is not None:
        candidates.add(data_dir)

    # Resolve up front so we never scandir a tree mid-deletion.
    targets: list[Path] = []
    for raw in candidates:
        if not _base()._is_safe_daemon_state_dir(raw, platform_paths=paths):
            _base().logger.warning("refusing to delete non-workgraph path: %s", raw)
            continue
        try:
            targets.append(raw.expanduser().resolve())
        except OSError:
            continue

    removed: list[Path] = []
    for target in sorted(targets, key=lambda p: len(str(p)), reverse=True):
        if not target.exists():
            continue
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=False)
        else:
            target.unlink()
        removed.append(target)
        _base().logger.info("removed daemon state %s", target)
    return removed


def uninstall_daemon(
    *,
    home: Path | None = None,
    unload: bool = True,
    config_path: Path | None = None,
    platform: Platform | None = None,
    label: str = LAUNCH_AGENT_LABEL,
) -> tuple[bool, list[Path]]:
    """Fully remove the macOS daemon: LaunchAgent + on-disk state.

    1. Resolve ``data_dir`` from daemon config (if present).
    2. Bootout and delete the LaunchAgent plist.
    3. Remove platform data / log / runtime dirs and the resolved ``data_dir``.

    Idempotent. Returns ``(plist_was_present, removed_state_dirs)``.

    ``label`` defaults to the production LaunchAgent label. Without it being
    threaded through (as it was not, until this fix), a caller isolating
    ``install``/``start``/``stop``/``status`` under a test label via
    ``label=``/``WORKGRAPH_LAUNCH_AGENT_LABEL`` would still have ``uninstall``
    silently bootout and delete the **real** production plist — the one
    subcommand of the five that was never given the isolation the others
    already had.
    """
    plat = platform or _base().get_platform()
    if plat.name != "darwin":
        raise RuntimeError("daemon uninstall is macOS-only")

    # Resolve before deleting config.toml inside data_dir.
    config, _resolved = _base().load_daemon_cli_config(config_path, platform=plat)
    data_dir = resolve_data_dir(config, plat)

    had_plist = _base().launch_agent_installed(home=home, label=label)
    _base().uninstall_launch_agent(home=home, unload=unload, label=label)
    removed = _base().remove_daemon_state_dirs(data_dir=data_dir, platform=plat)
    return had_plist, removed


def launch_agent_installed(
    *, home: Path | None = None, label: str = LAUNCH_AGENT_LABEL
) -> bool:
    """True when the LaunchAgent plist file exists on disk."""
    return cast(bool, _base().plist_path(home, label=label).is_file())


def launch_agent_loaded(*, label: str = LAUNCH_AGENT_LABEL) -> bool:
    """True when ``label`` is loaded in the user gui domain."""
    if _base().get_platform().name != "darwin":
        return False
    result = subprocess.run(
        ["launchctl", "print", f"{_base()._gui_domain()}/{label}"],
        check=False,
        capture_output=True,
        text=True,
        timeout=_base().LAUNCHCTL_TIMEOUT_S,
    )
    return result.returncode == 0


def start_daemon(*, home: Path | None = None, label: str = LAUNCH_AGENT_LABEL) -> None:
    """Bootstrap (if needed) and start the LaunchAgent. Idempotent when running."""
    dest = _base().plist_path(home, label=label)
    if not dest.is_file():
        raise RuntimeError(
            "LaunchAgent not installed. Run `workgraph daemon install` "
            "(or use `workgraph watch` in the foreground)."
        )
    if _base().get_platform().name != "darwin":
        raise RuntimeError("daemon start is macOS-only")

    # Ensure the job is enabled after an intentional stop/disable cycle.
    _base()._launchctl_enable(label=label)

    if _base()._settle_loaded(label=label):
        # Confirmed (not just a stale snapshot) already in the domain —
        # kickstart without -k so a healthy instance is not torn down; if
        # exited, launchd brings it up.
        _base()._launchctl_kickstart(force_restart=False, label=label)
        _base().logger.info("daemon start: service already loaded; kickstart requested")
        return

    _base()._launchctl_bootstrap(dest, label=label)
    _base().logger.info("daemon start: bootstrapped %s", dest)


def stop_daemon(
    data_dir: Path,
    *,
    home: Path | None = None,
    settle_seconds: float = 5.0,
    label: str = LAUNCH_AGENT_LABEL,
) -> None:
    """Stop the daemon without allowing KeepAlive to restart it.

    When the LaunchAgent plist is installed, this **bootouts** the service from
    launchd (plist file remains). ``launchctl kill`` alone is insufficient:
    KeepAlive would immediately relaunch the job.

    Idempotent: already-stopped / not-loaded is success.
    """
    dest = _base().plist_path(home, label=label)
    if dest.is_file() and _base().get_platform().name == "darwin":
        was_loaded = _base().launch_agent_loaded(label=label)
        for attempt in range(3):
            _base()._launchctl_bootout(label=label)
            if not _base().launch_agent_loaded(label=label):
                break
            time.sleep(0.2 * (attempt + 1))
        _base().logger.info(
            "daemon stop: bootout %s (was_loaded=%s, still_loaded=%s)",
            label,
            was_loaded,
            _base().launch_agent_loaded(label=label),
        )
        _base()._wait_until_stopped(
            data_dir, timeout_seconds=settle_seconds, label=label
        )
        return

    status = _base().probe_status(data_dir, label=label)
    if status.state == _base().DaemonState.NOT_RUNNING:
        _base().logger.info("daemon already not running")
        return
    if status.pid is not None and _base().pid_is_alive(status.pid):
        os.kill(status.pid, 15)  # SIGTERM — foreground watch without LaunchAgent
        _base().logger.info("sent SIGTERM to pid %s", status.pid)
        _base()._wait_until_stopped(
            data_dir, timeout_seconds=settle_seconds, label=label
        )
        return
    if status.state == _base().DaemonState.STALE:
        lock = lock_path_for(data_dir)
        lock.unlink(missing_ok=True)
        sock = ipc_path_for(data_dir)
        sock.unlink(missing_ok=True)
        _base().logger.info("cleared stale lock at %s", lock)


def _wait_until_stopped(
    data_dir: Path, *, timeout_seconds: float, label: str = LAUNCH_AGENT_LABEL
) -> None:
    """Poll until lock is gone or PID is dead (best-effort)."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        status = _base().probe_status(data_dir, label=label)
        if status.state == _base().DaemonState.NOT_RUNNING:
            return
        if status.state == _base().DaemonState.STALE:
            lock_path_for(data_dir).unlink(missing_ok=True)
            ipc_path_for(data_dir).unlink(missing_ok=True)
            return
        time.sleep(0.1)
    _base().logger.warning(
        "daemon stop: timed out waiting for lock release under %s",
        data_dir,
    )


def _launchctl_bootout(*, label: str = LAUNCH_AGENT_LABEL) -> None:
    """Unload from launchd. Idempotent (rc 3 = not loaded)."""
    result = subprocess.run(
        ["launchctl", "bootout", _base()._service_target(label=label)],
        check=False,
        capture_output=True,
        text=True,
        timeout=_base().LAUNCHCTL_TIMEOUT_S,
    )
    # 0 = success, 3 = no such process / not loaded
    if result.returncode not in (0, 3):
        _base().logger.debug(
            "launchctl bootout rc=%s stderr=%s",
            result.returncode,
            (result.stderr or result.stdout).strip(),
        )


def _launchctl_kickstart(
    *, force_restart: bool = False, label: str = LAUNCH_AGENT_LABEL
) -> None:
    argv = ["launchctl", "kickstart"]
    if force_restart:
        argv.append("-k")
    argv.append(_base()._service_target(label=label))
    result = subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        timeout=_base().LAUNCHCTL_TIMEOUT_S,
    )
    if result.returncode != 0:
        # Not loaded yet — caller should bootstrap; surface a clear error.
        raise RuntimeError(
            f"launchctl kickstart failed: {result.stderr or result.stdout}"
        )


def _base() -> Any:
    from workgraph import daemon as base

    return base
