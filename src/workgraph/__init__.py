# SPDX-License-Identifier: Apache-2.0
"""workgraph — orchestration daemon for CodeGraph, Graphify, and future tools.

Milestone 1 ships packaging and quality gates only. Public API surface here is
limited to package metadata (``__version__``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__all__ = ["__version__", "source_checkout"]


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
        return "0.176.8"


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
