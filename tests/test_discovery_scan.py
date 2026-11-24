# SPDX-License-Identifier: Apache-2.0
"""Tests for discovery scanning and git-dir helpers."""

from __future__ import annotations

import errno
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from helpers_discovery import make_git_repo, make_worktree_repo
from workgraph.discovery import scanner as scanner_mod
from workgraph.discovery.models import (
    GitPathKind,
    classify_git_relative,
    is_observe_only_git_relative,
    is_watched_git_relative,
    resolve_git_dir,
)
from workgraph.discovery.scanner import scan_root, scan_roots


def test_resolve_git_dir_regular(tmp_path: Path) -> None:
    repo = make_git_repo(tmp_path / "r")
    git_dir = resolve_git_dir(repo.path)
    assert git_dir == repo.git_dir


def test_resolve_git_dir_worktree(tmp_path: Path) -> None:
    real = tmp_path / "main.git"
    repo = make_worktree_repo(tmp_path / "wt", real)
    assert resolve_git_dir(repo.path) == real.resolve()


def test_resolve_git_dir_relative_pointer(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    real = tmp_path / "gitdir"
    real.mkdir()
    (real / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (wt / ".git").write_text("gitdir: ../gitdir\n", encoding="utf-8")
    assert resolve_git_dir(wt) == real.resolve()


def test_resolve_missing(tmp_path: Path) -> None:
    assert resolve_git_dir(tmp_path / "nope") is None


def test_primary_triggers_are_head_and_refs_only() -> None:
    assert is_watched_git_relative("HEAD")
    assert is_watched_git_relative("refs/heads/main")
    assert is_watched_git_relative("refs/tags/v1")
    assert classify_git_relative("HEAD") is GitPathKind.PRIMARY_TRIGGER
    assert classify_git_relative("refs/heads/main") is GitPathKind.PRIMARY_TRIGGER


def test_index_is_observe_only_not_a_trigger() -> None:
    assert not is_watched_git_relative("index")
    assert is_observe_only_git_relative("index")
    assert classify_git_relative("index") is GitPathKind.OBSERVE_ONLY


def test_other_git_paths_are_ignored_for_sync() -> None:
    assert not is_watched_git_relative("MERGE_HEAD")
    assert not is_watched_git_relative("rebase-merge/git-rebase-todo")
    assert not is_watched_git_relative("rebase-apply/rebasing")
    assert not is_watched_git_relative("objects/pack/foo")
    assert not is_watched_git_relative("config")
    assert classify_git_relative("config") is GitPathKind.IGNORE


def test_git_lock_files_do_not_trigger_sync() -> None:
    """Regression: refs/*.lock / HEAD.lock must not enqueue repo.sync storms."""
    assert not is_watched_git_relative("refs/heads/main.lock")
    assert not is_watched_git_relative("HEAD.lock")
    assert not is_watched_git_relative("packed-refs.lock")
    assert not is_watched_git_relative("refs/stash.lock")
    assert classify_git_relative("refs/heads/main.lock") is GitPathKind.IGNORE
    # Real ref updates still trigger.
    assert is_watched_git_relative("refs/heads/main")
    assert is_watched_git_relative("HEAD")


def test_scan_root_finds_nested(tmp_path: Path) -> None:
    a = make_git_repo(tmp_path / "proj" / "a")
    b = make_git_repo(tmp_path / "proj" / "nested" / "b")
    found = scan_root(tmp_path / "proj", max_depth=4)
    paths = {r.path for r in found}
    assert a.path in paths
    assert b.path in paths


def test_scan_roots_exclude(tmp_path: Path) -> None:
    keep = make_git_repo(tmp_path / "keep")
    make_git_repo(tmp_path / "skip-me")
    found = scan_roots([tmp_path], max_depth=2, exclude=("skip-*",))
    assert [r.path for r in found] == [keep.path]


def test_scan_prunes_excluded_before_descend(tmp_path: Path) -> None:
    """Excluded dirs must not be walked — a repo inside node_modules is invisible."""
    keep = make_git_repo(tmp_path / "keep")
    buried = make_git_repo(tmp_path / "node_modules" / "pkg")
    found = scan_root(tmp_path, max_depth=4, exclude=("node_modules",))
    paths = {r.path for r in found}
    assert keep.path in paths
    assert buried.path not in paths


def test_scan_roots_manual_opt_in_discovers_nested_repo_via_extra_root(
    tmp_path: Path,
) -> None:
    """ADR-0037 (c): a nested independent repo invisible to a single-root
    scan (Investigation 010 §4) becomes discoverable with zero scan_root /
    DiscoveryService changes by adding its own path as an *additional*
    discovery root — scan_roots() already treats each root as its own
    independent walk."""
    outer = make_git_repo(tmp_path / "outer")
    nested = make_git_repo(tmp_path / "outer" / "vendor" / "some-nested-clone")

    single_root = scan_roots([outer.path], max_depth=6)
    assert {r.path for r in single_root} == {outer.path}, (
        "confirms the gap this test's second assertion works around"
    )

    with_manual_root = scan_roots([outer.path, nested.path], max_depth=6)
    assert {r.path for r in with_manual_root} == {outer.path, nested.path}


def test_scan_does_not_descend_into_dot_git(tmp_path: Path) -> None:
    """Discovery stops at a repo; .git internals are never walked as roots."""
    repo = make_git_repo(tmp_path / "proj")
    # Plant a fake nested "repo" under .git that would only be found if we descend.
    decoy = repo.git_dir / "modules" / "decoy"
    decoy.mkdir(parents=True)
    (decoy / ".git").mkdir()
    (decoy / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    found = scan_root(tmp_path, max_depth=6, exclude=())
    assert [r.path for r in found] == [repo.path]


def test_permission_error_logs_once_and_continues(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """TCC-style PermissionError: warn once per path, keep scanning siblings."""
    keep = make_git_repo(tmp_path / "visible")
    blocked = tmp_path / "Documents"
    blocked.mkdir()
    make_git_repo(blocked / "secret")

    real_iterdir = Path.iterdir

    def iterdir_proxy(self: Path):
        if self.resolve() == blocked.resolve():
            raise PermissionError(errno.EPERM, "Operation not permitted", str(self))
        return real_iterdir(self)

    scanner_mod.clear_permission_warnings()
    with (
        caplog.at_level(logging.WARNING, logger="workgraph.discovery.scanner"),
        patch.object(Path, "iterdir", iterdir_proxy),
    ):
        found = scan_root(tmp_path, max_depth=4, exclude=())
        # Second pass must not emit another warning for the same directory.
        found_again = scan_root(tmp_path, max_depth=4, exclude=())

    paths = {r.path for r in found}
    assert keep.path in paths
    assert not any(str(blocked) in str(r.path) for r in found)
    assert {r.path for r in found_again} == paths

    messages = [r.message for r in caplog.records if "permission denied" in r.message]
    assert len(messages) == 1
    assert "Full Disk Access" in messages[0]
    assert str(blocked) in messages[0]
