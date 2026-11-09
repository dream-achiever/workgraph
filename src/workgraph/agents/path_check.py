# SPDX-License-Identifier: Apache-2.0
"""PATH shadowing check for ``agents doctor`` (product plan B1.5).

An executable in a user folder on ``PATH`` (for example ``~/.mcp/bin``) whose
name is also a system command, and which comes first on ``PATH``, silently
replaces that command for every shell and agent. Field case: an MCP launcher
named ``git``. The doctor reports each one as an error.
"""

from __future__ import annotations

import os
from pathlib import Path

SYSTEM_DIRS = (
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
    "/opt/homebrew/bin",
    "/usr/local/bin",
)


def _executables(folder: Path) -> list[str]:
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return []
    return [
        e.name
        for e in entries
        if not e.name.startswith(".") and e.is_file() and os.access(e, os.X_OK)
    ]


def shadowed_commands(
    path_env: str, system_dirs: tuple[str, ...] = SYSTEM_DIRS
) -> list[tuple[str, str, str]]:
    """``(name, shadowing executable, system executable it hides)``, in PATH order.

    Only commands that actually resolve to the non-system copy are listed: the
    system folder must come later on ``PATH``. A system folder hiding another
    system folder (Homebrew ``git`` before ``/usr/bin/git``) is normal and is
    not reported.
    """
    system = {os.path.normpath(os.path.expanduser(d)) for d in system_dirs}
    folders: list[tuple[Path, bool]] = []
    seen: set[str] = set()
    for raw in path_env.split(os.pathsep):
        if not raw:
            continue
        norm = os.path.normpath(os.path.expanduser(raw))
        if norm in seen:
            continue
        seen.add(norm)
        folders.append((Path(norm), norm in system))
    first: dict[str, tuple[Path, bool]] = {}  # name -> folder it resolves to
    later_system: dict[str, Path] = {}  # name -> first system folder after that
    for folder, is_system in folders:
        for name in _executables(folder):
            if name not in first:
                first[name] = (folder, is_system)
            elif is_system and not first[name][1] and name not in later_system:
                later_system[name] = folder
    order = {folder: i for i, (folder, _) in enumerate(folders)}
    found = [
        (name, str(first[name][0] / name), str(sys_folder / name))
        for name, sys_folder in later_system.items()
    ]
    return sorted(found, key=lambda t: (order[Path(t[1]).parent], t[0]))
