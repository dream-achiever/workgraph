# SPDX-License-Identifier: Apache-2.0
"""The one dispatcher LaunchAgent (macOS).

- ``StartCalendarInterval`` every 5 minutes: launchd runs one missed slot
  right after wake, so a sleeping laptop catches up when it opens.
- ``RunAtLoad`` covers login; ``WatchPaths`` on the system network
  configuration starts a tick when the network changes.
- A full ``PATH`` (``tool_path_dirs`` includes ``/usr/sbin`` and ``/sbin``)
  and logs under ``~/Library/Logs/workgraph/jobs/``.

All ``launchctl`` calls go through an injectable runner so tests never touch
the user's real launchd domain.
"""

from __future__ import annotations

import plistlib
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

LABEL = "com.workgraph.agents-schedule"
TICK_MINUTES = tuple(range(0, 60, 5))
NETWORK_PATH = "/Library/Preferences/SystemConfiguration"
LaunchCtl = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _launchctl(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", *argv], capture_output=True, text=True, check=False, timeout=30
    )


def program_argv() -> list[str]:
    from workgraph.daemon import resolve_workgraph_executable

    return [*resolve_workgraph_executable(), "agents", "schedule", "dispatch"]


def plist_file(paths: HubPaths) -> Path:
    return paths.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def render_plist(paths: HubPaths, argv: list[str] | None = None) -> str:
    from workgraph.agents.schedule.runner import log_dir
    from workgraph.daemon import tool_path_dirs

    logs = log_dir(paths)
    data: dict[str, Any] = {
        "Label": LABEL,
        "ProgramArguments": argv or program_argv(),
        "RunAtLoad": True,
        "StartCalendarInterval": [{"Minute": m} for m in TICK_MINUTES],
        "WatchPaths": [NETWORK_PATH],
        "ThrottleInterval": 60,
        "StandardOutPath": str(logs / "dispatcher.out.log"),
        "StandardErrorPath": str(logs / "dispatcher.err.log"),
        "WorkingDirectory": str(paths.home),
        "EnvironmentVariables": {"PATH": ":".join(tool_path_dirs(paths.home))},
        "ProcessType": "Background",
        "LowPriorityIO": True,
    }
    return plistlib.dumps(data).decode("utf-8")


def _uid() -> int:
    import os

    return os.getuid()


def install(
    paths: HubPaths, *, launchctl: LaunchCtl | None = None, load: bool = True
) -> Path:
    from workgraph.agents.schedule.runner import log_dir

    run = launchctl or _launchctl
    log_dir(paths).mkdir(parents=True, exist_ok=True)
    dest = plist_file(paths)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(dest, render_plist(paths))
    if load:
        domain = f"gui/{_uid()}"
        run(["bootout", f"{domain}/{LABEL}"])
        done = run(["bootstrap", domain, str(dest)])
        if done.returncode not in (0, 5, 17, 37):  # 5/17/37: already loaded
            raise RuntimeError(f"launchctl bootstrap failed: {done.stderr.strip()}")
    return dest


def uninstall(
    paths: HubPaths, *, launchctl: LaunchCtl | None = None, unload: bool = True
) -> bool:
    run = launchctl or _launchctl
    if unload:
        run(["bootout", f"gui/{_uid()}/{LABEL}"])
    dest = plist_file(paths)
    if dest.is_file():
        dest.unlink()
        return True
    return False


def status(paths: HubPaths, *, launchctl: LaunchCtl | None = None) -> dict[str, Any]:
    """Installed, loaded, and launchd's own view (state, runs, last exit)."""
    run = launchctl or _launchctl
    out: dict[str, Any] = {"label": LABEL, "installed": plist_file(paths).is_file()}
    try:
        done = run(["print", f"gui/{_uid()}/{LABEL}"])
    except (OSError, subprocess.SubprocessError) as exc:
        out.update(loaded=False, error=str(exc))
        return out
    out["loaded"] = done.returncode == 0
    if done.returncode == 0:
        for line in done.stdout.splitlines():
            key, _, value = line.strip().partition(" = ")
            if key in ("state", "runs", "last exit code", "pid"):
                out[key.replace(" ", "_")] = value
    return out
