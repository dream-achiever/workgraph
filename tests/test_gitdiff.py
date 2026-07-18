# SPDX-License-Identifier: Apache-2.0
"""Real-git tests for Milestone 2a diff extraction."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from workgraph.gitdiff import (
    ChangedFile,
    DiffStatus,
    GitObjectNotFoundError,
    changed_files_between,
)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "workgraph-test@example.com")
    _git(path, "config", "user.name", "workgraph Test")
    # Keep rename behavior independent of ambient user config in helper setup;
    # the utility itself always passes --find-renames.
    _git(path, "config", "diff.renames", "false")
    return path


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD").stdout.decode().strip()


def _by_path(changes: list[ChangedFile]) -> dict[str, ChangedFile]:
    return {c.path: c for c in changes}


def test_added_modified_deleted(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "r")
    (repo / "keep.txt").write_text("keep\n", encoding="utf-8")
    (repo / "gone.txt").write_text("gone\n", encoding="utf-8")
    (repo / "edit.txt").write_text("v1\n", encoding="utf-8")
    old = _commit_all(repo, "base")

    (repo / "edit.txt").write_text("v2\n", encoding="utf-8")
    (repo / "gone.txt").unlink()
    (repo / "new.txt").write_text("new\n", encoding="utf-8")
    new = _commit_all(repo, "delta")

    changes = changed_files_between(repo, old, new)
    by = _by_path(changes)
    assert by["new.txt"].status is DiffStatus.ADDED
    assert by["edit.txt"].status is DiffStatus.MODIFIED
    assert by["gone.txt"].status is DiffStatus.DELETED
    assert "keep.txt" not in by


def test_rename_with_find_renames_despite_config_false(tmp_path: Path) -> None:
    """Utility forces --find-renames; ambient diff.renames=false must not win."""
    repo = _init_repo(tmp_path / "r")
    (repo / "old-name.txt").write_text("same-content\n", encoding="utf-8")
    old = _commit_all(repo, "before rename")

    _git(repo, "mv", "old-name.txt", "new-name.txt")
    new = _commit_all(repo, "after rename")

    # Control: without rename detection this is A+D under diff.renames=false.
    control = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "diff",
            "-z",
            "--name-status",
            "--no-renames",
            old,
            new,
        ],
        check=True,
        capture_output=True,
    )
    assert b"R" not in control.stdout  # no rename records
    assert b"A\x00new-name.txt\x00" in control.stdout
    assert b"D\x00old-name.txt\x00" in control.stdout

    changes = changed_files_between(repo, old, new)
    assert len(changes) == 1
    assert changes[0].status is DiffStatus.RENAMED
    assert changes[0].path == "new-name.txt"
    assert changes[0].old_path == "old-name.txt"


def test_unicode_and_special_character_filenames(tmp_path: Path) -> None:
    """NUL parsing must preserve unicode paths (no C-quoting from git)."""
    repo = _init_repo(tmp_path / "r")
    unicode_name = "café-文件.txt"
    special_name = "weird name [1].txt"
    (repo / unicode_name).write_text("u\n", encoding="utf-8")
    (repo / special_name).write_text("s\n", encoding="utf-8")
    (repo / "plain.txt").write_text("p\n", encoding="utf-8")
    old = _commit_all(repo, "unicode base")

    (repo / unicode_name).write_text("u2\n", encoding="utf-8")
    (repo / special_name).unlink()
    (repo / "added-文件.txt").write_text("a\n", encoding="utf-8")
    new = _commit_all(repo, "unicode delta")

    # Empirical: without -z, git quotes the unicode path.
    quoted = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "core.quotepath=true",
            "diff",
            "--name-only",
            old,
            new,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "\\" in quoted or '"' in quoted

    changes = changed_files_between(repo, old, new)
    by = _by_path(changes)
    assert unicode_name in by
    assert by[unicode_name].status is DiffStatus.MODIFIED
    assert special_name in by
    assert by[special_name].status is DiffStatus.DELETED
    assert by["added-文件.txt"].status is DiffStatus.ADDED
    # Paths must be real unicode, not C-quoted escapes.
    assert "\\303" not in by[unicode_name].path
    assert not by[unicode_name].path.startswith('"')


def test_merge_commit_as_one_side(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "r")
    (repo / "root.txt").write_text("root\n", encoding="utf-8")
    _commit_all(repo, "root")
    _git(repo, "checkout", "-qb", "side")
    (repo / "side-only.txt").write_text("side\n", encoding="utf-8")
    _commit_all(repo, "side")
    branches = _git(repo, "branch", "--list").stdout.decode()
    main = "main" if "main" in branches else "master"
    _git(repo, "checkout", "-q", main)
    _git(repo, "merge", "--no-ff", "-m", "merge side", "side")
    merge = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    parent1 = _git(repo, "rev-parse", f"{merge}^1").stdout.decode().strip()

    changes = changed_files_between(repo, parent1, merge)
    by = _by_path(changes)
    assert by["side-only.txt"].status is DiffStatus.ADDED
    assert "root.txt" not in by


def test_invalid_sha_raises_typed_error(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "r")
    (repo / "f.txt").write_text("x\n", encoding="utf-8")
    head = _commit_all(repo, "one")
    bogus = "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"

    with pytest.raises(GitObjectNotFoundError):
        changed_files_between(repo, bogus, head)
    with pytest.raises(GitObjectNotFoundError):
        changed_files_between(repo, head, bogus)
