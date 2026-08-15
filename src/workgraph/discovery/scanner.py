# SPDX-License-Identifier: Apache-2.0
"""Scan filesystem roots for git repositories."""

from __future__ import annotations

import errno
import fnmatch
from collections.abc import Iterable
from pathlib import Path

from workgraph.discovery.models import (
    DiscoveredRepo,
    GitDirLayout,
    classify_git_dir,
    fingerprint_git_dir,
    resolve_git_dir,
)
from workgraph.log import get_logger

logger = get_logger(__name__)

# Paths we have already warned about for TCC / permission denials this process.
_permission_warned: set[str] = set()

# Never descend into a repo's .git tree during discovery; the watcher observes it.
_ALWAYS_SKIP_NAMES = frozenset({".git"})


def _stops_scan_descent(layout: GitDirLayout) -> bool:
    """Whether ``scan_root`` should stop descending after registering ``layout``.

    Always ``True`` today. ``SUBMODULE`` is matched first so non-descent for
    git submodules (``.git`` file → ``.git/modules/<name>``) is an explicit
    policy decision — Investigation 042 I3 — not only an emergent side
    effect of the generic prune that also covers nested worktrees.
    """
    if layout is GitDirLayout.SUBMODULE:
        return True
    return layout in {
        GitDirLayout.MAIN,
        GitDirLayout.WORKTREE,
        GitDirLayout.OTHER,
    }


def _is_excluded(path: Path, root: Path, patterns: tuple[str, ...]) -> bool:
    if not patterns:
        return False
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.as_posix()
    name = path.name
    for pattern in patterns:
        if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(rel, pattern):
            return True
    return False


def _is_permission_denied(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        return exc.errno in {errno.EPERM, errno.EACCES}
    return False


def _warn_permission_once(path: Path) -> None:
    """Log Full Disk Access guidance once per blocked directory per process."""
    key = str(path)
    if key in _permission_warned:
        return
    _permission_warned.add(key)
    logger.warning(
        "permission denied scanning %s — grant Full Disk Access to the "
        "workgraph process in System Settings → Privacy & Security → "
        "Full Disk Access so repositories under Desktop, Documents, or "
        "Downloads can be included; skipping this directory",
        path,
    )


def clear_permission_warnings() -> None:
    """Reset the once-per-path permission warning set (tests only)."""
    _permission_warned.clear()


def scan_root(
    root: Path,
    *,
    max_depth: int = 6,
    exclude: tuple[str, ...] = (),
) -> list[DiscoveredRepo]:
    """Depth-first scan under ``root`` for working trees containing ``.git``.

    Excluded directories and ``.git`` are pruned **before** descent (children
    matching exclude are never pushed onto the walk stack), so heavy trees such
    as ``node_modules`` are not walked and discarded after the fact.
    """
    root = root.expanduser()
    try:
        if not root.is_dir():
            logger.warning("discovery root missing or not a directory: %s", root)
            return []
    except OSError as exc:
        if _is_permission_denied(exc):
            _warn_permission_once(root)
        else:
            logger.warning("discovery root unreadable: %s (%s)", root, exc)
        return []

    found: list[DiscoveredRepo] = []
    # (path, depth from root)
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        current, depth = stack.pop()
        if current is not root and _is_excluded(current, root, exclude):
            continue
        git_dir = resolve_git_dir(current)
        if git_dir is not None:
            try:
                fp = fingerprint_git_dir(git_dir)
            except OSError:
                continue
            layout = classify_git_dir(git_dir)
            found.append(
                DiscoveredRepo(
                    path=current.resolve(),
                    git_dir=git_dir,
                    fingerprint=fp,
                )
            )
            # Do not descend into a nested repo tree (or its .git internals).
            # See _stops_scan_descent / classify_git_dir (Investigation 042 I3).
            if _stops_scan_descent(layout):
                continue
        if depth >= max_depth:
            continue
        try:
            children = sorted(current.iterdir(), key=lambda p: p.name, reverse=True)
        except OSError as exc:
            if _is_permission_denied(exc):
                _warn_permission_once(current)
            continue
        for child in children:
            try:
                if not child.is_dir() or child.is_symlink():
                    continue
            except OSError as exc:
                if _is_permission_denied(exc):
                    _warn_permission_once(child)
                continue
            # Prune before push — never pay walk cost inside excluded / .git.
            if child.name in _ALWAYS_SKIP_NAMES:
                continue
            if _is_excluded(child, root, exclude):
                continue
            stack.append((child, depth + 1))
    return found


def scan_roots(
    roots: Iterable[Path],
    *,
    max_depth: int = 6,
    exclude: tuple[str, ...] = (),
) -> list[DiscoveredRepo]:
    """Scan multiple roots; de-duplicate by resolved repo path."""
    by_path: dict[Path, DiscoveredRepo] = {}
    for root in roots:
        for repo in scan_root(root, max_depth=max_depth, exclude=exclude):
            by_path[repo.path] = repo
    return sorted(by_path.values(), key=lambda r: str(r.path))
