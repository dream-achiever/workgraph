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

A bump is **owed** for every such commit since the last ``vX.Y.Z`` tag, so a
release that was missed (a malformed subject, ``--no-verify``) is made by the
next commit on the release branch, whatever its type. A commit that sets the
version by hand gets its missing tag. ``--check-message FILE`` is the
``commit-msg`` hook: it refuses a commit that changes package code unless the
subject is Conventional Commits, so the miss cannot start in the first place.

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
# Wrappers a person or an agent puts before the real subject.
WRAPPER_RE = re.compile(
    r"^\W*(?:(?:suggested|proposed)\s+)?(?:commit\s+(?:message|subject)|subject)\s*:\s*",
    re.I,
)
RANK = {"patch": 1, "minor": 2, "major": 3}
SKIP_SUBJECTS = ("Merge ", "Revert ", "fixup!", "squash!", "amend!")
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


def clean_subject(subject: str) -> str:
    """The subject without a ``Suggested commit message:`` style wrapper or quotes."""
    text = WRAPPER_RE.sub("", subject.strip())
    return text.strip().strip("`'\"").strip()


def bump_kind(message: str) -> str | None:
    """``major`` / ``minor`` / ``patch`` for a commit message, or None."""
    subject, _, body = message.partition("\n")
    match = TYPE_RE.match(clean_subject(subject))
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
        notes = subject if subject.startswith("- ") else f"- {subject}"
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


def last_tag(root: Path) -> str:
    return git(
        root, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", check=False
    ).strip()


def owed(root: Path, current: str) -> tuple[str | None, list[str]]:
    """Strongest bump and the subjects owed by package-code commits since the last tag.

    Only when the last tag is the current version (a version set by hand, or a
    fresh bump, clears the debt). Without a tag, only HEAD counts.
    """
    tag = last_tag(root)
    span = f"{tag}..HEAD" if tag and tag[1:] == current else "HEAD~0"
    args = ["log", "-1"] if span == "HEAD~0" else ["log", span]
    out = git(root, *args, "--format=%H%x1f%B%x1e", check=False)
    best: str | None = None
    subjects: list[str] = []
    for chunk in out.split("\x1e"):
        sha, _, message = chunk.strip().partition("\x1f")
        kind = bump_kind(message)
        if not sha or kind is None:
            continue
        names = git(
            root, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha
        ).split()
        if not any(n.startswith(CODE_PREFIXES) for n in names):
            continue
        subjects.append(clean_subject(message.partition("\n")[0]))
        if best is None or RANK[kind] > RANK[best]:
            best = kind
    return best, list(reversed(subjects))


def tag_version(root: Path, version: str, subject: str) -> str:
    tag = f"v{version}"
    if not git(root, "tag", "--list", tag).strip():
        git(root, "tag", "-a", tag, "-m", f"workgraph {version}: {subject}")
    return tag


def ensure_tag(root: Path, version: str) -> str:
    """Tag the commit that set ``version`` when its tag is missing (a hand bump)."""
    tag = f"v{version}"
    if git(root, "tag", "--list", tag).strip():
        return ""
    sha = git(
        root, "log", "-1", "--format=%H", f"-Sversion = \"{version}\"",
        "--", "pyproject.toml", check=False,
    ).strip()  # fmt: skip
    if not sha:
        return ""
    git(root, "tag", "-a", tag, sha, "-m", f"workgraph {version}")
    return tag


def check_message(root: Path, message_file: Path) -> str | None:
    """Why a commit message must be refused, or None. Used by ``commit-msg``."""
    if os.environ.get("WORKGRAPH_NO_BUMP") == "1":
        return None
    git_dir = Path(git(root, "rev-parse", "--absolute-git-dir").strip())
    if should_skip(root, git_dir):
        return None
    lines = [
        line
        for line in message_file.read_text(encoding="utf-8").splitlines()
        if not line.startswith("#")
    ]
    subject = next((line for line in lines if line.strip()), "").strip()
    if subject.startswith(SKIP_SUBJECTS) or TYPE_RE.match(subject):
        return None
    staged = git(root, "diff", "--cached", "--name-only", check=False).split()
    if not any(n.startswith(CODE_PREFIXES) for n in staged):
        return None
    return (
        f"commit subject {subject!r} is not Conventional Commits, so no release "
        "would be made.\nUse `type(scope): summary` (feat, fix, perf, refactor, "
        "improve, docs, test, chore),\nwritten as the subject itself, with no "
        "'Suggested commit message:' prefix.\nSkip once: WORKGRAPH_NO_BUMP=1."
    )


def run(root: Path, *, dry_run: bool = False) -> str:
    git_dir = Path(git(root, "rev-parse", "--absolute-git-dir").strip())
    reason = should_skip(root, git_dir)
    if reason:
        return f"no bump: {reason}"
    message = git(root, "log", "-1", "--format=%B")
    pyproject_path = root / "pyproject.toml"
    pyproject = pyproject_path.read_text(encoding="utf-8")
    current = read_version(pyproject)
    subject = clean_subject(message.partition("\n")[0])
    healed = "" if dry_run else ensure_tag(root, current)
    note = f"; tagged missing {healed}" if healed else ""
    parent_version = git(root, "show", "HEAD~1:pyproject.toml", check=False)
    if parent_version and read_version(parent_version) != current:
        return f"no bump: this commit already changes the version{note}"
    kind, owed_subjects = owed(root, current)
    if kind is None:
        return (
            f"no bump: no feature or fix in package code since the last release{note}"
        )
    new = next_version(current, kind)
    if dry_run:
        return f"would bump {current} -> {new} ({kind})"
    notes = "\n".join(f"- {s}" for s in owed_subjects)
    today = _dt.date.today().isoformat()
    edits = {
        "pyproject.toml": lambda t: set_pyproject(t, new),
        "uv.lock": lambda t: set_uv_lock(t, current, new),
        "src/workgraph/__init__.py": lambda t: set_init(t, current, new),
        "CHANGELOG.md": lambda t: set_changelog(t, new, notes, today),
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
    tag = tag_version(root, new, subject)
    return f"bumped {current} -> {new} ({kind}); tagged {tag}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="Say what would happen")
    parser.add_argument("--check", action="store_true", help="Exit 1 on errors")
    parser.add_argument(
        "--check-message", metavar="FILE", help="commit-msg hook: refuse a bad subject"
    )
    args = parser.parse_args(argv)
    try:
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
        if args.check_message:
            problem = check_message(root, Path(args.check_message))
            if problem:
                print(f"workgraph version: {problem}", file=sys.stderr)
                return 1
            return 0
        print(f"workgraph version: {run(root, dry_run=args.dry_run)}")
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"workgraph version: bump failed: {exc}", file=sys.stderr)
        return 1 if args.check else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
