#!/usr/bin/env python3
"""stop hook: follow up only for missing docs/BUILT.md — never for tests or commits.

Unit-test runs (and their pass/fail summary) and commit subjects belong in the
agent's main reply (``.cursor/rules/end-of-turn-checklist.mdc`` §§2-3). Emitting
a ``followup_message`` solely to request pytest confirmation or a commit subject
creates a second user-visible prompt; that is forbidden.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys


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
        rest = line[3:].strip()
        if " -> " in rest:
            rest = rest.split(" -> ", 1)[1]
        paths.add(rest)
    return paths


_IGNORABLE_PREFIXES = (
    ".coverage",
    "htmlcov/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "graphify-out/",
    ".codegraph/",
    "site/",
    ".venv/",
    "uv.lock",
)

_HOOK_SELF = {
    "docs/BUILT.md",
    ".cursor/rules/update-built-doc.mdc",
    ".cursor/rules/end-of-turn-checklist.mdc",
    ".cursor/rules/graphify-update-after-edits.mdc",
    ".cursor/hooks.json",
    ".cursor/hooks/remind-end-of-turn.py",
    ".cursor/hooks/graphify-update-on-stop.py",
}


def _material(changed: set[str]) -> set[str]:
    return {
        p
        for p in changed
        if not any(p == pref or p.startswith(pref) for pref in _IGNORABLE_PREFIXES)
    }


def main() -> None:
    with contextlib.suppress(OSError):
        sys.stdin.read()

    changed = _git_changed_paths()
    if not changed:
        print("{}")
        return

    material = _material(changed)
    if not material:
        print("{}")
        return

    if material <= _HOOK_SELF:
        print("{}")
        return

    built = "docs/BUILT.md"
    docs_interesting = any(
        p.startswith(
            ("src/", "tests/", "docs/", "README.md", "CHANGELOG.md", "pyproject.toml")
        )
        or p in {"README.md", "CHANGELOG.md"}
        for p in material
    )
    built_missing = docs_interesting and built not in material

    # Intentionally omit pytest / commit-subject reminders: those must appear in
    # the main task reply (checklist §§2-3), not as a stop-hook follow-up prompt.
    if not built_missing:
        print("{}")
        return

    sample = ", ".join(sorted(material)[:8])
    suffix = ", …" if len(material) > 8 else ""
    print(
        json.dumps(
            {
                "followup_message": (
                    f"Working tree has material changes ({sample}{suffix}) but "
                    f"`{built}` was not updated. "
                    "Refresh Current snapshot + Session log."
                )
            }
        )
    )


if __name__ == "__main__":
    main()
