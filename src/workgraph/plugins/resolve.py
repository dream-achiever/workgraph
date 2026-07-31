# SPDX-License-Identifier: Apache-2.0
"""Resolve external tool binaries (PATH + config override)."""

from __future__ import annotations

import shutil
from pathlib import Path


class ToolNotFoundError(FileNotFoundError):
    """Raised when a required CLI binary cannot be resolved."""

    def __init__(self, name: str, *, override: Path | None = None) -> None:
        self.tool_name = name
        self.override = override
        if override is not None:
            msg = (
                f"{name!r} binary not found at configured path {override}. "
                f"Install the tool or fix [tools.{name}] binary in config."
            )
        else:
            msg = (
                f"{name!r} not found on PATH. Install it, or set "
                f'[tools.{name}] binary = "/absolute/path/{name}" in config '
                f"(env workgraph_{name.upper()}_BINARY also works)."
            )
        super().__init__(msg)


def resolve_tool_binary(name: str, override: Path | None = None) -> Path:
    """Return an absolute path to ``name``, or raise :class:`ToolNotFoundError`."""
    if override is not None:
        path = override.expanduser()
        if path.is_file() and os_access_executable(path):
            return path.resolve()
        raise ToolNotFoundError(name, override=path)

    found = shutil.which(name)
    if found is None:
        raise ToolNotFoundError(name)
    # Transient: consumed only to spawn this call's own subprocess, never
    # written into persisted config/plist state — not R28's shape.
    return Path(found).resolve()  # resolve-ok: transient subprocess use, not persisted


def os_access_executable(path: Path) -> bool:
    """True if ``path`` exists and appears executable (or is a file on Windows)."""
    import os
    import sys

    if not path.is_file():
        return False
    if sys.platform.startswith("win"):
        return True
    return os.access(path, os.X_OK)
