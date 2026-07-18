#!/usr/bin/env python3
"""stop hook: remind agent about docs, tests, and a one-line commit message."""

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
    ".cursor/hooks.json",
    ".cursor/hooks/remind-end-of-turn.py",
}


def _material(changed: set[str]) -> set[str]:
    return {
        p
        for p in changed
        if not any(p == pref or p.startswith(pref) for pref in _IGNORABLE_PREFIXES)
    }


def _suggest_commit_subject(material: set[str]) -> str:
    if any(p.startswith("src/workgraph/daemon") for p in material):
        return "fix(daemon): clarify status after uninstall; full state cleanup"
    if any(p.startswith("src/") for p in material):
        return "fix: address latest code changes"
    if any(p.startswith(".cursor/") for p in material):
        return "chore(cursor): tighten end-of-turn docs/tests/commit checklist"
    if any(p.startswith("docs/") for p in material):
        return "docs: sync living docs with latest changes"
    return "chore: sync working-tree changes"


def main() -> None:
    try:
        sys.stdin.read()
    except OSError:
        pass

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
    src_changed = any(p.startswith("src/") for p in material)
    tests_changed = any(p.startswith("tests/") for p in material)
    docs_interesting = any(
        p.startswith(("src/", "tests/", "docs/", "README.md", "CHANGELOG.md", "pyproject.toml"))
        or p in {"README.md", "CHANGELOG.md"}
        for p in material
    )
    built_missing = docs_interesting and built not in material

    parts: list[str] = []
    sample = ", ".join(sorted(material)[:8])
    suffix = ", …" if len(material) > 8 else ""

    if built_missing:
        parts.append(
            f"Working tree has material changes ({sample}{suffix}) but "
            f"`{built}` was not updated. Refresh Current snapshot + Session log."
        )
    if src_changed and not tests_changed:
        parts.append(
            "Source under `src/` changed without matching `tests/` edits in this "
            "tree — run the focused unit suite (`uv run pytest tests/test_<area>.py -q`) "
            "and fix failures before stopping."
        )
    elif src_changed:
        parts.append(
            "Source changed — confirm unit tests were run this turn "
            "(`uv run pytest` on the affected files)."
        )

    parts.append(
        "End the reply with a one-liner commit subject "
        f"(suggested: `{_suggest_commit_subject(material)}`). "
        "Do not create a git commit unless the user asked."
    )

    print(json.dumps({"followup_message": " ".join(parts)}))


if __name__ == "__main__":
    main()
