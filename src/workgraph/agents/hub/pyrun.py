# SPDX-License-Identifier: Apache-2.0
"""How to run a repo's Python tools (ADR-0105): shared by ``evolve`` probes and
``improve``, so neither feature imports the other."""

from __future__ import annotations

import shutil
from pathlib import Path


def python_prefix(repo: Path) -> list[str] | None:
    """``uv run --quiet`` for a uv project, the repo's ``.venv`` python ``-m``
    otherwise; None when the repo has neither."""
    uv = shutil.which("uv")
    if uv and (repo / "uv.lock").is_file():
        return [uv, "run", "--quiet"]
    venv = repo / ".venv" / "bin" / "python"
    if venv.is_file():
        return [str(venv), "-m"]
    return None
