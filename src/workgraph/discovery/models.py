# SPDX-License-Identifier: Apache-2.0
"""Repository discovery models and git-dir path helpers."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class RepoStatus(StrEnum):
    """Lifecycle of a registered repository."""

    ACTIVE = "active"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class DiscoveredRepo:
    """A git working tree found on disk."""

    path: Path
    git_dir: Path
    fingerprint: str


@dataclass(frozen=True, slots=True)
class Repository:
    """Persisted repository row."""

    id: str
    path: Path
    git_dir: Path
    fingerprint: str
    status: RepoStatus
    dirty: bool
    last_seen_at: str
    created_at: str
    updated_at: str


def resolve_git_dir(repo_path: Path) -> Path | None:
    """Return the absolute git directory for ``repo_path``, or ``None``.

    Supports regular repos (``.git/`` directory) and worktrees (``.git`` file
    with ``gitdir:`` pointer). Does not invoke the ``git`` binary.
    """
    marker = repo_path / ".git"
    if not marker.exists():
        return None
    if marker.is_dir():
        return marker.resolve()
    if marker.is_file():
        text = marker.read_text(encoding="utf-8", errors="replace").strip()
        for line in text.splitlines():
            if line.lower().startswith("gitdir:"):
                raw = line.split(":", 1)[1].strip()
                git_dir = Path(raw)
                if not git_dir.is_absolute():
                    git_dir = (repo_path / git_dir).resolve()
                else:
                    git_dir = git_dir.resolve()
                return git_dir if git_dir.exists() else None
    return None


class GitDirLayout(StrEnum):
    """On-disk layout of a resolved git admin directory.

    Distinguishes linked-worktree admin dirs (``…/.git/worktrees/<name>/``)
    from submodule module dirs (``…/.git/modules/<name>/``). Both use a
    ``.git`` *file* with a ``gitdir:`` pointer; only the path shape differs
    (Investigation 042 finding I3).
    """

    MAIN = "main"
    """Ordinary ``.git/`` directory (or bare common dir used as main)."""

    WORKTREE = "worktree"
    """Linked worktree admin dir under ``.git/worktrees/<name>/``."""

    SUBMODULE = "submodule"
    """Submodule module dir under ``.git/modules/<name>/``."""

    OTHER = "other"
    """``gitdir:`` target that is neither ``worktrees/`` nor ``modules/``."""


def classify_git_dir(git_dir: Path) -> GitDirLayout:
    """Classify ``git_dir`` by path shape (worktree vs submodule vs main).

    Does not invoke the ``git`` binary. Recognition is path-based: a
    ``…/.git/modules/…`` segment means :attr:`GitDirLayout.SUBMODULE`;
    ``…/.git/worktrees/…`` means :attr:`GitDirLayout.WORKTREE`. Used so
    submodule non-double-registration is an explicit, tested invariant
    rather than only an emergent side effect of ``scan_root`` non-descent.
    """
    resolved = git_dir.resolve()
    parts = resolved.parts
    for i, part in enumerate(parts):
        if i == 0:
            continue
        if part == "modules" and parts[i - 1] == ".git":
            return GitDirLayout.SUBMODULE
        if part == "worktrees" and parts[i - 1] == ".git":
            return GitDirLayout.WORKTREE
    if resolved.name == ".git":
        return GitDirLayout.MAIN
    return GitDirLayout.OTHER


def is_submodule_git_dir(git_dir: Path) -> bool:
    """Return True when ``git_dir`` is a submodule module admin directory."""
    return classify_git_dir(git_dir) is GitDirLayout.SUBMODULE


def resolve_common_git_dir(git_dir: Path) -> Path:
    """Return the shared git dir for a worktree ``git_dir``, else ``git_dir``.

    Linked worktrees store ``commondir`` (usually ``../..``) pointing at the
    main repo's ``.git``. Config, objects, and remotes live there — not under
    ``.git/worktrees/<name>/``. Does not invoke the ``git`` binary.
    """
    common_ptr = git_dir / "commondir"
    if not common_ptr.is_file():
        return git_dir.resolve()
    try:
        raw = common_ptr.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return git_dir.resolve()
    if not raw:
        return git_dir.resolve()
    common = Path(raw)
    if not common.is_absolute():
        common = (git_dir / common).resolve()
    else:
        common = common.resolve()
    return common if common.is_dir() else git_dir.resolve()


def read_current_branch(repo_path: Path) -> str | None:
    """Return the branch name ``HEAD`` points at, or ``None`` if detached.

    Reads ``HEAD`` directly (``ref: refs/heads/<branch>``) via
    :func:`resolve_git_dir` — no ``git`` binary, matching this module's
    existing FS-primary style (ADR-0017).
    """
    git_dir = resolve_git_dir(repo_path)
    if git_dir is None:
        return None
    head_path = git_dir / "HEAD"
    if not head_path.is_file():
        return None
    try:
        text = head_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    prefix = "ref: refs/heads/"
    if not text.startswith(prefix):
        return None
    branch = text[len(prefix) :].strip()
    return branch or None


def fingerprint_git_dir(git_dir: Path) -> str:
    """Identity for move detection on POSIX (``st_dev:st_ino``).

    macOS/Linux only for now. Windows NTFS File IDs are a deliberate gap —
    see ADR-0017. Do not treat this string as meaningful on Windows.
    """
    st = git_dir.stat()
    return f"{st.st_dev}:{st.st_ino}"


class GitPathKind(StrEnum):
    """Classification of a path under ``.git/`` relative to sync triggering."""

    PRIMARY_TRIGGER = "primary_trigger"
    """Resets debounce / enqueues ``repo.sync`` (see :func:`classify_git_relative`)."""

    OBSERVE_ONLY = "observe_only"
    """Notable but must not trigger sync (currently ``index``)."""

    IGNORE = "ignore"


def classify_git_relative(rel_posix: str) -> GitPathKind:
    """Classify a path relative to ``git_dir`` for change-detection policy."""
    name = rel_posix.replace("\\", "/").lstrip("./")
    # Git writes ``*.lock`` beside refs/HEAD during updates; those must not
    # enqueue sync (would multiply jobs on every commit/rebase/fetch).
    if name.endswith(".lock") or any(
        part.endswith(".lock") for part in name.split("/")
    ):
        return GitPathKind.IGNORE
    if name == "HEAD":
        return GitPathKind.PRIMARY_TRIGGER
    if name == "refs" or name.startswith("refs/"):
        return GitPathKind.PRIMARY_TRIGGER
    if name in {"logs/HEAD", "reftable/tables.list"}:
        # A commit, reset or pull in a linked worktree moves a ref in the main
        # repo's git dir; in the worktree's own git dir only the HEAD reflog
        # changes. Repos with the reftable format have no loose refs at all
        # (ADR-0114). ``git status`` writes neither.
        return GitPathKind.PRIMARY_TRIGGER
    if name == "index":
        # IDEs poll ``git status`` and touch the index constantly; never use
        # this to reset debounce or enqueue jobs (ADR-0017).
        return GitPathKind.OBSERVE_ONLY
    return GitPathKind.IGNORE


def is_watched_git_relative(rel_posix: str) -> bool:
    """Return True if a change of the path must trigger a sync."""
    return classify_git_relative(rel_posix) is GitPathKind.PRIMARY_TRIGGER


def is_observe_only_git_relative(rel_posix: str) -> bool:
    """Return True for non-triggering observations (e.g. ``index``)."""
    return classify_git_relative(rel_posix) is GitPathKind.OBSERVE_ONLY


JOB_KIND_REPO_SYNC = "repo.sync"


def coalesce_key_for(repo_id: str) -> str:
    """Job coalesce key enforcing one in-flight sync intent per repo."""
    return f"repo-sync:{repo_id}"
