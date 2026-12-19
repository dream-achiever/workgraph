#!/usr/bin/env python3
"""stop hook: run ``graphify update .`` after material code/doc edits.

Fails open: missing ``graphify``, non-zero exit, or timeout must never block
the agent (Cursor hooks are fail-open by default — see RISKS.md R30). Emits no
``followup_message``; the update is a side effect, not a second user prompt.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Paths whose edits warrant refreshing the local graphify graph (AST-only).
_TRIGGER_PREFIXES = (
    "src/",
    "tests/",
    "scripts/",
    "docs/",
    ".cursor/rules/",
    ".cursor/hooks/",
)

_TRIGGER_EXACT = frozenset(
    {
        "README.md",
        "CHANGELOG.md",
        "pyproject.toml",
        "CLAUDE.md",
        "VISION.md",
    }
)

_IGNORABLE_PREFIXES = (
    "graphify-out/",
    ".codegraph/",
    ".workgraph-data",
    "htmlcov/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    ".venv/",
    "site/",
)


def _git_changed_paths() -> set[str]:
    try:
        out = subprocess.check_output(
            ["git", "status", "--porcelain", "-uall"],
            cwd=_REPO_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return set()
    paths: set[str] = set()
    for line in out.splitlines():
        if len(line) < 4:
            continue
        rest = line[3:].strip()
        if " -> " in rest:
            rest = rest.split(" -> ", 1)[1]
        paths.add(rest)
    return paths


def _needs_update(changed: set[str]) -> bool:
    material = {
        p
        for p in changed
        if not any(p == pref or p.startswith(pref) for pref in _IGNORABLE_PREFIXES)
    }
    if not material:
        return False
    return any(
        p in _TRIGGER_EXACT or any(p.startswith(pref) for pref in _TRIGGER_PREFIXES)
        for p in material
    )


def _run_graphify_update() -> None:
    binary = shutil.which("graphify")
    if binary is None:
        return
    env = os.environ.copy()
    # AST-only rebuild; never wait on LLM clustering for a stop-hook side effect.
    try:
        subprocess.run(
            [binary, "update", ".", "--no-cluster"],
            cwd=_REPO_ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return


def main() -> None:
    with contextlib.suppress(OSError):
        sys.stdin.read()

    if _needs_update(_git_changed_paths()):
        _run_graphify_update()

    print("{}")


if __name__ == "__main__":
    main()
