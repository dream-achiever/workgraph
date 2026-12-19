# SPDX-License-Identifier: Apache-2.0
"""The brief's LaunchAgent: every 30 minutes, after wake and at login (macOS).

Calendar slots (``StartCalendarInterval`` at :00 and :30) survive sleep:
launchd runs one missed slot right after wake, so opening the laptop starts
a run. ``RunAtLoad`` covers login. Each run exits at once unless a brief slot
is due (``slots.due_slots``), so the cost of a check is one small process.
"""

from __future__ import annotations

import plistlib
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

LABEL = "com.workgraph.agents-brief"
CHECK_MINUTES = (0, 30)


def program_argv() -> list[str]:
    from workgraph.daemon import resolve_workgraph_executable

    return [*resolve_workgraph_executable(), "agents", "brief", "run", "--scheduled"]


def log_dir(paths: HubPaths) -> Path:
    return paths.home / "Library" / "Logs" / "workgraph"


def render_plist(paths: HubPaths, argv: list[str] | None = None) -> str:
    from workgraph.daemon import tool_path_dirs

    logs = log_dir(paths)
    data: dict[str, Any] = {
        "Label": LABEL,
        "ProgramArguments": argv or program_argv(),
        "RunAtLoad": True,
        "StartCalendarInterval": [{"Minute": m} for m in CHECK_MINUTES],
        "StandardOutPath": str(logs / "agents-brief.out.log"),
        "StandardErrorPath": str(logs / "agents-brief.err.log"),
        "WorkingDirectory": str(paths.home),
        "EnvironmentVariables": {"PATH": ":".join(tool_path_dirs(paths.home))},
        "ProcessType": "Background",
        "LowPriorityIO": True,
    }
    return plistlib.dumps(data).decode("utf-8")


def plist_file(paths: HubPaths) -> Path:
    from workgraph.daemon import plist_path

    return plist_path(paths.home, label=LABEL)


def install(paths: HubPaths, *, load: bool = True) -> Path:
    from workgraph.daemon import _launchctl_bootout, _launchctl_bootstrap
    from workgraph.platform import get_platform

    if get_platform().name != "darwin":
        raise RuntimeError("the brief schedule is macOS-only")
    log_dir(paths).mkdir(parents=True, exist_ok=True)
    dest = plist_file(paths)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(dest, render_plist(paths))
    if load:
        _launchctl_bootout(label=LABEL)
        _launchctl_bootstrap(dest, label=LABEL)
    return dest


def uninstall(paths: HubPaths, *, unload: bool = True) -> bool:
    from workgraph.daemon import _launchctl_bootout

    if unload:
        _launchctl_bootout(label=LABEL)
    dest = plist_file(paths)
    if dest.is_file():
        dest.unlink()
        return True
    return False


def status(paths: HubPaths) -> dict[str, bool]:
    from workgraph.daemon import launch_agent_loaded

    return {
        "installed": plist_file(paths).is_file(),
        "loaded": launch_agent_loaded(label=LABEL),
    }
