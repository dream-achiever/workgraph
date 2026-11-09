#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Bump workgraph's version after a feature or fix commit (ADR-0055).

Run by the ``post-commit`` hook that ``scripts/install-git-hooks.sh`` installs.
It reads the commit subject (Conventional Commits) and, when the commit changes
package code on a release branch, bumps the version and amends it into the
same commit:

- ``feat``                               -> minor (0.8.0 -> 0.9.0)
- ``fix`` / ``perf`` / ``refactor`` / ``improve`` -> patch (0.8.0 -> 0.8.1)
- ``!`` after the type or ``BREAKING CHANGE`` in the body -> major, or minor
  while the version is still 0.x
- anything else (``docs``, ``test``, ``chore`` ...) -> no bump

It updates ``pyproject.toml``, the ``workgraph`` entry in ``uv.lock``, the
fallback in ``src/workgraph/__init__.py`` and ``CHANGELOG.md`` (the
``[Unreleased]`` notes move under the new version; the commit subject is added
when there were none), amends the commit, and creates an annotated tag
``vX.Y.Z`` so ``git push`` (with ``push.followTags``) publishes it.

A changed version is what makes ``workgraph update`` restart the daemon
(ADR-0038), so every shipped feature or fix reaches the running daemon.

It never runs during a rebase, merge, cherry-pick or revert, on other branches,
or when the commit already changes the version. Exit code is always 0 unless
``--check`` is used, so a failure never blocks a commit. Environment:

- ``WORKGRAPH_BUMPING=1``      set while amending; makes the nested hook a no-op
- ``WORKGRAPH_NO_BUMP=1``      skip for one commit
- ``git config workgraph.bumpBranches "main release"`` (default: ``main``)
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import re
import subprocess
import sys
from pathlib import Path

TYPE_RE = re.compile(r"^(?P<type>[a-z]+)(?:\([^)]*\))?(?P<bang>!)?:\s")
MINOR = {"feat"}
PATCH = {"fix", "perf", "refactor", "improve"}
CODE_PREFIXES = ("src/", "pyproject.toml")
IN_PROGRESS = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
)


def git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def bump_kind(message: str) -> str | None:
    """``major`` / ``minor`` / ``patch`` for a commit message, or None."""
    subject, _, body = message.partition("\n")
    match = TYPE_RE.match(subject.strip())
    if not match:
        return None
    if match.group("bang") or re.search(r"^BREAKING[ -]CHANGE:", body, re.M):
        return "major"
    kind = match.group("type")
    if kind in MINOR:
        return "minor"
    if kind in PATCH:
        return "patch"
    return None


def next_version(current: str, kind: str) -> str:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", current.strip())
    if not match:
        raise ValueError(f"version {current!r} is not X.Y.Z")
    major, minor, patch = (int(part) for part in match.groups())
    if kind == "major" and major == 0:
        kind = "minor"  # pre-1.0: a breaking change is a minor bump
    if kind == "major":
        return f"{major + 1}.0.0"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def read_version(pyproject: str) -> str:
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
    if not match:
        raise ValueError("no version in pyproject.toml")
    return match.group(1)


def set_pyproject(text: str, new: str) -> str:
    return re.sub(r'(?m)^(version\s*=\s*)"[^"]+"', rf'\g<1>"{new}"', text, count=1)


def set_uv_lock(text: str, old: str, new: str) -> str:
    pattern = rf'(\[\[package\]\]\nname = "workgraph"\nversion = )"{re.escape(old)}"'
    return re.sub(pattern, rf'\g<1>"{new}"', text, count=1)


def set_init(text: str, old: str, new: str) -> str:
    return text.replace(f'return "{old}"', f'return "{new}"', 1)


def set_changelog(text: str, new: str, subject: str, today: str) -> str:
    """Move the [Unreleased] notes under a new version heading."""
    head = "## [Unreleased]"
    if head not in text:
        return text
    before, _, rest = text.partition(head)
    nxt = re.search(r"(?m)^## \[", rest)
    unreleased = rest[: nxt.start()] if nxt else rest
    after = rest[nxt.start() :] if nxt else ""
    notes = unreleased.strip("\n")
    if not notes.strip():
        notes = f"- {subject}"
    text = f"{before}{head}\n\n## [{new}] - {today}\n\n{notes}\n\n{after}"
    return text.rstrip("\n") + "\n"


def should_skip(root: Path, git_dir: Path) -> str | None:
    if os.environ.get("WORKGRAPH_BUMPING") == "1":
        return "already bumping"
    if os.environ.get("WORKGRAPH_NO_BUMP") == "1":
        return "WORKGRAPH_NO_BUMP=1"
    for marker in IN_PROGRESS:
        if (git_dir / marker).exists():
            return f"{marker} in progress"
    branch = git(root, "branch", "--show-current", check=False).strip()
    configured = git(root, "config", "--get", "workgraph.bumpBranches", check=False)
    allowed = configured.split() or ["main"]
    if branch not in allowed:
        name = branch or "(detached)"
        return f"branch {name} is not a release branch ({' '.join(allowed)})"
    return None


def changed_files(root: Path) -> list[str]:
    out = git(
        root, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "HEAD"
    )
    return [line for line in out.splitlines() if line]


def run(root: Path, *, dry_run: bool = False) -> str:
    git_dir = Path(git(root, "rev-parse", "--absolute-git-dir").strip())
    reason = should_skip(root, git_dir)
    if reason:
        return f"no bump: {reason}"
    message = git(root, "log", "-1", "--format=%B")
    kind = bump_kind(message)
    if kind is None:
        return "no bump: commit type does not ship a feature or fix"
    files = changed_files(root)
    if not any(f.startswith(CODE_PREFIXES) for f in files):
        return "no bump: no package code changed"
    pyproject_path = root / "pyproject.toml"
    pyproject = pyproject_path.read_text(encoding="utf-8")
    current = read_version(pyproject)
    parent_version = git(root, "show", "HEAD~1:pyproject.toml", check=False)
    if parent_version and read_version(parent_version) != current:
        return "no bump: this commit already changes the version"
    new = next_version(current, kind)
    if dry_run:
        return f"would bump {current} -> {new} ({kind})"
    subject = message.partition("\n")[0].strip()
    today = _dt.date.today().isoformat()
    edits = {
        "pyproject.toml": lambda t: set_pyproject(t, new),
        "uv.lock": lambda t: set_uv_lock(t, current, new),
        "src/workgraph/__init__.py": lambda t: set_init(t, current, new),
        "CHANGELOG.md": lambda t: set_changelog(t, new, subject, today),
    }
    touched = []
    for name, edit in edits.items():
        path = root / name
        if path.is_file():
            old_text = path.read_text(encoding="utf-8")
            new_text = edit(old_text)
            if new_text != old_text:
                path.write_text(new_text, encoding="utf-8")
                touched.append(name)
    git(root, "add", "--", *touched)
    env = {**os.environ, "WORKGRAPH_BUMPING": "1", "GRAPHIFY_SKIP_HOOK": "1"}
    subprocess.run(
        ["git", "-C", str(root), "commit", "--amend", "--no-edit", "--no-verify"],
        env=env, check=True, capture_output=True, text=True,
    )  # fmt: skip
    tag = f"v{new}"
    if not git(root, "tag", "--list", tag).strip():
        git(root, "tag", "-a", tag, "-m", f"workgraph {new}: {subject}")
    return f"bumped {current} -> {new} ({kind}); tagged {tag}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="Say what would happen")
    parser.add_argument("--check", action="store_true", help="Exit 1 on errors")
    args = parser.parse_args(argv)
    try:
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
        print(f"workgraph version: {run(root, dry_run=args.dry_run)}")
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"workgraph version: bump failed: {exc}", file=sys.stderr)
        return 1 if args.check else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
