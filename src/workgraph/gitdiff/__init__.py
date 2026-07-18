# SPDX-License-Identifier: Apache-2.0
"""Diff extraction between two known commits (Milestone 2a).

Standalone utility for Phase 2 incremental sync. Callers supply both SHAs;
this module does not decide first-sync / missing-prior-SHA policy (2c).

Design notes
------------
- Shells out to ``git diff`` (same convention as Graphify's ``rev-parse HEAD``).
- Uses ``-z`` + ``--name-status``: without ``-z``, git C-quotes non-ASCII
  paths (verified empirically), which breaks newline-based parsing.
- Passes ``--find-renames`` explicitly so rename detection does not depend on
  ambient ``diff.renames`` (unset defaults to on for Apple Git 2.50, but
  ``diff.renames=false`` flips renames to A+D). Stable across machines.
- Does **not** reuse :class:`~workgraph.plugins.process.ProcessRunner`: that
  runner is ``text=True`` and lives under the plugin package. NUL-delimited
  path bytes need a bytes capture; a focused private runner here is cleaner
  than stretching the plugin boundary.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

__all__ = [
    "DEFAULT_GIT_DIFF_TIMEOUT_SECONDS",
    "ChangedFile",
    "DiffStatus",
    "GitDiffCommandError",
    "GitDiffError",
    "GitDiffTimeoutError",
    "GitObjectNotFoundError",
    "changed_files_between",
]

DEFAULT_GIT_DIFF_TIMEOUT_SECONDS = 30.0


class DiffStatus(StrEnum):
    """``git diff --name-status`` status letter (rename/copy score stripped)."""

    ADDED = "A"
    COPIED = "C"
    DELETED = "D"
    MODIFIED = "M"
    RENAMED = "R"
    TYPE_CHANGED = "T"
    UNMERGED = "U"
    UNKNOWN = "?"


@dataclass(frozen=True, slots=True)
class ChangedFile:
    """One path changed between two commits.

    For renames/copies, ``path`` is the new path and ``old_path`` is the prior
    path. Other statuses leave ``old_path`` as ``None``.
    """

    path: str
    status: DiffStatus
    old_path: str | None = None


class GitDiffError(Exception):
    """Base error for :func:`changed_files_between`."""


class GitObjectNotFoundError(GitDiffError):
    """One or both SHAs do not resolve to objects in the repository."""


class GitDiffTimeoutError(GitDiffError):
    """``git diff`` exceeded the configured timeout."""


class GitDiffCommandError(GitDiffError):
    """``git diff`` failed for a reason other than missing objects / timeout."""


def changed_files_between(
    repo_path: Path,
    old_sha: str,
    new_sha: str,
    *,
    timeout_seconds: float = DEFAULT_GIT_DIFF_TIMEOUT_SECONDS,
    git_binary: Path | str | None = None,
) -> list[ChangedFile]:
    """Return files changed from ``old_sha`` to ``new_sha`` in ``repo_path``.

    Both SHAs must already be known, valid inputs. Raises
    :class:`GitObjectNotFoundError` when either does not resolve.
    """
    root = repo_path.expanduser().resolve()
    if not root.is_dir():
        raise GitDiffCommandError(f"repository path is not a directory: {root}")

    git = _resolve_git_binary(git_binary)
    argv = [
        git,
        "-C",
        str(root),
        "diff",
        "-z",
        "--name-status",
        "--find-renames",
        old_sha,
        new_sha,
    ]
    try:
        completed = subprocess.run(
            argv,
            check=False,
            capture_output=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitDiffTimeoutError(
            f"git diff timed out after {timeout_seconds:.0f}s "
            f"(old={old_sha!r} new={new_sha!r} repo={root})"
        ) from exc
    except OSError as exc:
        raise GitDiffCommandError(f"failed to execute git: {exc}") from exc

    if completed.returncode != 0:
        stderr = (completed.stderr or b"").decode("utf-8", errors="replace")
        if _looks_like_missing_object(stderr):
            raise GitObjectNotFoundError(
                f"git object not found for diff {old_sha}..{new_sha} in {root}: "
                f"{stderr.strip() or f'exit {completed.returncode}'}"
            )
        raise GitDiffCommandError(
            f"git diff failed (exit {completed.returncode}) for "
            f"{old_sha}..{new_sha} in {root}: {stderr.strip() or 'no stderr'}"
        )

    return _parse_name_status_z(completed.stdout or b"")


def _resolve_git_binary(git_binary: Path | str | None) -> str:
    if git_binary is not None:
        return str(Path(git_binary))
    found = shutil.which("git")
    if found is None:
        raise GitDiffCommandError("git not found on PATH")
    return found


def _looks_like_missing_object(stderr: str) -> bool:
    lower = stderr.lower()
    return any(
        needle in lower
        for needle in (
            "bad object",
            "unknown revision",
            "invalid object name",
            "bad revision",
            "does not have a commit",
        )
    )


def _parse_name_status_z(raw: bytes) -> list[ChangedFile]:
    """Parse ``git diff -z --name-status`` stdout (bytes, NUL-delimited)."""
    if not raw:
        return []
    parts: Sequence[bytes] = raw.split(b"\0")
    out: list[ChangedFile] = []
    i = 0
    while i < len(parts):
        token = parts[i]
        if token == b"":
            i += 1
            continue
        status_raw = token.decode("utf-8", errors="surrogateescape")
        letter = status_raw[0] if status_raw else "?"
        try:
            status = DiffStatus(letter)
        except ValueError:
            status = DiffStatus.UNKNOWN
        i += 1
        if status in {DiffStatus.RENAMED, DiffStatus.COPIED}:
            if i + 1 >= len(parts):
                raise GitDiffCommandError(
                    f"truncated rename/copy record in git diff -z "
                    f"output: {status_raw!r}"
                )
            old_path = parts[i].decode("utf-8", errors="surrogateescape")
            new_path = parts[i + 1].decode("utf-8", errors="surrogateescape")
            i += 2
            out.append(
                ChangedFile(path=new_path, status=status, old_path=old_path or None)
            )
        else:
            if i >= len(parts):
                raise GitDiffCommandError(
                    f"truncated path record in git diff -z output: {status_raw!r}"
                )
            path = parts[i].decode("utf-8", errors="surrogateescape")
            i += 1
            if path == "" and status_raw == "":
                continue
            out.append(ChangedFile(path=path, status=status, old_path=None))
    return out
