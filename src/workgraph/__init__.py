# SPDX-License-Identifier: Apache-2.0
"""workgraph — orchestration daemon for CodeGraph, Graphify, and future tools.

Milestone 1 ships packaging and quality gates only. Public API surface here is
limited to package metadata (``__version__``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__all__ = ["__version__", "source_checkout", "stable_tool_path"]


def _pin_install_paths(paths: list[str], pkg_path: list[str], prefix: str) -> None:
    """Resolve the import folders under ``prefix`` to the folder they point at now.

    ``<uv tools>/workgraph/lib`` is a symlink the self-install swaps to the next
    version folder (ADR-0108). A process started as ``<uv tools>/workgraph/bin/python``
    sees the fixed folder; resolving it once at start makes every later import, and
    ``importlib.metadata``, read the version this process began with. A folder that
    is not a symlink comes back unchanged, so a checkout or a plain install is not
    touched."""
    import os

    root = prefix.rstrip(os.sep) + os.sep
    for found in (paths, pkg_path):
        for i, entry in enumerate(found):
            if entry.startswith(root):
                found[i] = os.path.realpath(entry)


def stable_tool_path(path: str) -> str:
    """The fixed ``uv tool`` path for a path inside a per-version install.

    The self-install builds each version in ``<versions>/<id>/workgraph`` and points
    the fixed ``<uv tools>/workgraph`` at it; ``<id>/stable-path`` names that fixed
    folder (ADR-0108). A resolved path inside a version folder maps back to the fixed
    one, so nothing stored (a LaunchAgent, an MCP config) names a version folder a
    later install removes. Any other path is returned unchanged."""
    import os

    here = os.path.abspath(path)
    up = here
    while True:
        parent = os.path.dirname(up)
        if parent == up:
            return path
        if os.path.basename(up) == "workgraph":
            try:
                with open(os.path.join(parent, "stable-path"), encoding="utf-8") as fh:
                    stable = fh.read().strip()
            except OSError:
                stable = ""
            if stable:
                return os.path.normpath(os.path.join(stable, os.path.relpath(here, up)))
        up = parent


def source_checkout() -> Path | None:
    """The git checkout this code runs from (an editable install, such as a
    project ``.venv``), else None for a normal installed copy."""
    root = Path(__file__).resolve().parents[2]  # <root>/src/workgraph/__init__.py
    if (root / ".git").exists() and (root / "pyproject.toml").is_file():
        return root
    return None


def _source_version(root: Path) -> str | None:
    """``[project].version`` of the checkout: an editable install keeps the
    version recorded when it was linked (it showed 0.92.0 while the code was
    0.93.2), so the checkout itself is the truth."""
    import tomllib

    try:
        project = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if project.get("name") != "workgraph" or not project.get("version"):
        return None
    return str(project["version"])


def _read_version() -> str:
    """Resolve the version (single source: pyproject.toml): the checkout's
    own when running from one, else the installed distribution's."""
    from importlib.metadata import PackageNotFoundError

    version = globals().get("version") or __getattr__("version")  # a test patch
    root = source_checkout()
    found = _source_version(root) if root else None
    if found:
        return found
    try:
        return str(version("workgraph"))
    except PackageNotFoundError:
        # Editable/partial checkouts without an installed dist — keep tests honest.
        return "0.176.10"


def __getattr__(name: str) -> Any:
    """``__version__`` is read on first use, not at import: the hooks that run
    on every tool call and prompt import this package and never need it, and
    reading it imports ``importlib.metadata`` (~14 ms; Stage F, ADR-0105)."""
    if name == "__version__":
        found = _read_version()
        globals()["__version__"] = found  # later reads skip this function
        return found
    if name in ("version", "PackageNotFoundError"):  # old module names, kept
        import importlib.metadata

        value = getattr(importlib.metadata, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _pin_this_install() -> None:
    import sys

    _pin_install_paths(sys.path, __path__, sys.prefix)


_pin_this_install()
