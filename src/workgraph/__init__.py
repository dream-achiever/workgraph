# SPDX-License-Identifier: Apache-2.0
"""workgraph — orchestration daemon for CodeGraph, Graphify, and future tools.

Milestone 1 ships packaging and quality gates only. Public API surface here is
limited to package metadata (``__version__``).
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

__all__ = ["__version__"]


def _read_version() -> str:
    """Resolve the installed distribution version (single source: pyproject.toml)."""
    try:
        return version("workgraph")
    except PackageNotFoundError:
        # Editable/partial checkouts without an installed dist — keep tests honest.
        return "0.62.0"


__version__ = _read_version()
