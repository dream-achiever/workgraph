# SPDX-License-Identifier: Apache-2.0
"""scripts/install-git-hooks.sh: reinstall workgraph on every `git pull`
(including one that brings nothing) and on a commit to a release branch, never
on fetch/checkout/amend or a commit to another branch; bump the version after a
feature or fix commit (ADR-0055)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts/install-git-hooks.sh"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def clone(tmp_path: Path) -> tuple[Path, Path, Path]:
    """upstream + clone whose self-install script only logs its reason."""
    log = tmp_path / "log"
    up = tmp_path / "up"
    (up / "scripts/git-hooks").mkdir(parents=True)
    stub = up / "scripts/git-hooks/workgraph-self-install.sh"
    stub.write_text(f'#!/bin/sh\necho "$1" >> "{log}"\n')
    shutil.copy(INSTALLER, up / "scripts/install-git-hooks.sh")
    _git(up, "init", "-q", "-b", "main")
    _git(up, "add", "-A")
    _git(up, "commit", "-qm", "a")
    down = tmp_path / "down"
    subprocess.run(["git", "clone", "-q", str(up), str(down)], check=True)
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh"],
        cwd=down,
        check=True,
        capture_output=True,
    )
    return up, down, log


def _run(log: Path, repo: Path, *args: str) -> list[str]:
    log.write_text("")
    _git(repo, *args)
    return log.read_text().split()


def test_every_pull_installs_exactly_once(clone: tuple[Path, Path, Path]) -> None:
    up, down, log = clone
    assert _run(log, down, "pull", "-q") == ["pull"]  # already up to date
    assert _run(log, down, "pull", "-q", "--rebase") == ["pull"]
    _git(up, "commit", "-q", "--allow-empty", "-m", "b")
    assert _run(log, down, "pull", "-q", "--no-rebase") == ["pull"]
    _git(up, "commit", "-q", "--allow-empty", "-m", "c")
    assert _run(log, down, "pull", "-q", "--rebase") == ["pull"]


def test_commit_on_main_installs_once(clone: tuple[Path, Path, Path]) -> None:
    _up, down, log = clone
    assert _run(log, down, "commit", "-q", "--allow-empty", "-m", "x") == [
        "post-commit"
    ]


def test_other_operations_do_not_install(clone: tuple[Path, Path, Path]) -> None:
    _up, down, log = clone
    assert _run(log, down, "fetch", "-q") == []
    assert _run(log, down, "checkout", "-q", "-b", "feat") == []
    assert _run(log, down, "commit", "-q", "--allow-empty", "-m", "x") == []
    assert _run(log, down, "commit", "-q", "--amend", "--allow-empty", "-m", "y") == []


def test_release_branches_are_configurable(clone: tuple[Path, Path, Path]) -> None:
    _up, down, log = clone
    _git(down, "config", "workgraph.bumpBranches", "main dev")
    _git(down, "checkout", "-q", "-b", "dev")
    assert _run(log, down, "commit", "-q", "--allow-empty", "-m", "x") == [
        "post-commit"
    ]


def test_post_commit_block_runs_before_other_tools(
    clone: tuple[Path, Path, Path],
) -> None:
    """A tool block that exits early (graphify's does) must not hide ours."""
    _up, down, log = clone
    hook = down / ".git/hooks/post-commit"
    hook.write_text(hook.read_text() + "exit 0\n# other-tool-block\n")
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh"],
        cwd=down,
        check=True,
        capture_output=True,
    )
    text = hook.read_text()
    assert text.index("workgraph-self-install-start") < text.index("other-tool-block")
    assert text.count("workgraph-self-install-start") == 1
    assert _run(log, down, "commit", "-q", "--allow-empty", "-m", "x") == [
        "post-commit"
    ]


def test_merge_outside_pull_still_installs(clone: tuple[Path, Path, Path]) -> None:
    up, down, log = clone
    _git(up, "commit", "-q", "--allow-empty", "-m", "b")
    _git(down, "fetch", "-q")
    assert _run(log, down, "merge", "-q", "origin/main") == ["post-merge"]


def test_uninstall_removes_the_pull_trigger(clone: tuple[Path, Path, Path]) -> None:
    _up, down, log = clone
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh", "--uninstall"],
        cwd=down,
        check=True,
        capture_output=True,
    )
    assert _run(log, down, "pull", "-q") == []
