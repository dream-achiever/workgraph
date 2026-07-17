#!/usr/bin/env python3
"""stop hook: remind agent to update docs/BUILT.md when other files changed."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _git_changed_paths() -> set[str]:
    try:
        out = subprocess.check_output(
            ["git", "status", "--porcelain", "-uall"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return set()
    paths: set[str] = set()
    for line in out.splitlines():
        if len(line) < 4:
            continue
        # status XY + space + path (or "old -> new")
        rest = line[3:].strip()
        if " -> " in rest:
            rest = rest.split(" -> ", 1)[1]
        paths.add(rest)
    return paths


def main() -> None:
    # Consume stdin (Cursor stop payload); we only key off git dirty state.
    try:
        sys.stdin.read()
    except OSError:
        pass

    root = Path(__file__).resolve().parents[2]
    built = "docs/BUILT.md"
    changed = _git_changed_paths()
    if not changed:
        print("{}")
        return

    # Ignore noise that should not force a BUILT refresh.
    ignorable_prefixes = (
        ".coverage",
        "htmlcov/",
        ".pytest_cache/",
        ".mypy_cache/",
        ".ruff_cache/",
        "graphify-out/",
        ".codegraph/",
        "site/",
        ".venv/",
        "uv.lock",  # lock-only churn alone is not a capability change
    )
    material = {
        p
        for p in changed
        if not any(p == pref or p.startswith(pref) for pref in ignorable_prefixes)
    }
    if not material:
        print("{}")
        return

    if built in material or any(p.startswith(".cursor/rules/update-built-doc") for p in material):
        # Already touched this turn (or only the rule itself).
        if material <= {built, ".cursor/rules/update-built-doc.mdc", ".cursor/hooks.json", ".cursor/hooks/remind-built-doc.py"}:
            print("{}")
            return
        # Other material + BUILT already updated — fine.
        print("{}")
        return

    # Capability-ish paths without a BUILT update.
    interesting = any(
        p.startswith(
            (
                "src/",
                "tests/",
                "docs/",
                "README.md",
                "CHANGELOG.md",
                "pyproject.toml",
            )
        )
        or p == "README.md"
        or p == "CHANGELOG.md"
        for p in material
    )
    if not interesting:
        print("{}")
        return

    msg = (
        f"Working tree has material changes ({', '.join(sorted(material)[:8])}"
        f"{', …' if len(material) > 8 else ''}) but `{built}` was not updated. "
        f"Update `{built}` Current snapshot + Session log now, then stop."
    )
    print(json.dumps({"followup_message": msg}))


if __name__ == "__main__":
    main()
