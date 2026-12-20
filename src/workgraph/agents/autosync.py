# SPDX-License-Identifier: Apache-2.0
"""LaunchAgent that runs ``workgraph agents sync`` on change and every 5 min.

``WatchPaths`` covers the registry, the central AGENTS.md and every client's
MCP config, so a server added in any IDE reaches the others within seconds;
``StartInterval`` is the fallback for everything launchd cannot watch
(skills folders, repo pulls). Installing it retires the hand-rolled
``com.local.mcp-sync`` agent this feature replaces (ADR-0042), because two
syncers writing different generated text into the same files would flip
them back and forth every run.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_clients import client_watch_paths
from workgraph.daemon import (
    _launchctl_bootout,
    _launchctl_bootstrap,
    launch_agent_loaded,
    plist_path,
    render_plist,
    resolve_workgraph_executable,
)
from workgraph.platform import get_platform
from workgraph.state import write_text_atomic

AUTOSYNC_LABEL = "com.workgraph.agents-sync"
LEGACY_LABEL = "com.local.mcp-sync"
AUTOSYNC_INTERVAL_SECONDS = 300


def autosync_program_argv() -> list[str]:
    return [*resolve_workgraph_executable(), "agents", "sync", "--quiet", "--notify"]


def autosync_path_env(home: Path) -> str:
    """Explicit PATH: launchd jobs get a minimal one, but sync runs git.

    The claude CLI is never run (it may be disabled or logged out); its folder
    stays on PATH only so the rendered plist does not change.
    """
    dirs = [str(home / ".local/bin")]
    claude = shutil.which("claude")
    if claude:
        dirs.append(str(Path(claude).parent))
    dirs += ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    return os.pathsep.join(dict.fromkeys(dirs))


def render_autosync_plist(paths: HubPaths, log_dir: Path) -> str:
    return cast(
        str,
        render_plist(
            program_argv=autosync_program_argv(),
            stdout_path=log_dir / "agents-sync.out.log",
            stderr_path=log_dir / "agents-sync.err.log",
            workdir=paths.home,
            label=AUTOSYNC_LABEL,
            keep_alive=False,
            run_at_load=True,
            start_interval_seconds=AUTOSYNC_INTERVAL_SECONDS,
            watch_paths=[
                paths.registry,
                paths.instructions,
                paths.agents_dir / "hooks.json",
                paths.agents_dir / "chains.json",
                *client_watch_paths(paths),
            ],
            environment={"PATH": autosync_path_env(paths.home)},
        ),
    )


@dataclass(frozen=True, slots=True)
class AutosyncInstall:
    plist: Path
    loaded: bool
    retired_legacy: bool


def install_autosync(
    paths: HubPaths | None = None, *, load: bool = True
) -> AutosyncInstall:
    hub = paths or HubPaths.default()
    plat = get_platform()
    if plat.name != "darwin":
        raise RuntimeError(f"agents autosync is macOS-only (this is {plat.name!r})")
    log_dir = plat.default_paths().log_dir
    log_dir.mkdir(parents=True, exist_ok=True)

    retired = False
    legacy = plist_path(hub.home, label=LEGACY_LABEL)
    if legacy.is_file():
        if load:
            _launchctl_bootout(label=LEGACY_LABEL)
        legacy.unlink()
        retired = True

    dest = plist_path(hub.home, label=AUTOSYNC_LABEL)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(dest, render_autosync_plist(hub, log_dir))
    if load:
        _launchctl_bootout(label=AUTOSYNC_LABEL)  # reload picks up a new plist
        _launchctl_bootstrap(dest, label=AUTOSYNC_LABEL)
    return AutosyncInstall(dest, load, retired)


def uninstall_autosync(paths: HubPaths | None = None, *, unload: bool = True) -> bool:
    hub = paths or HubPaths.default()
    dest = plist_path(hub.home, label=AUTOSYNC_LABEL)
    if unload:
        _launchctl_bootout(label=AUTOSYNC_LABEL)
    if dest.is_file():
        dest.unlink()
        return True
    return False


def autosync_status(paths: HubPaths | None = None) -> dict[str, bool]:
    hub = paths or HubPaths.default()
    return {
        "installed": plist_path(hub.home, label=AUTOSYNC_LABEL).is_file(),
        "loaded": launch_agent_loaded(label=AUTOSYNC_LABEL),
        "legacy_installed": plist_path(hub.home, label=LEGACY_LABEL).is_file(),
    }
