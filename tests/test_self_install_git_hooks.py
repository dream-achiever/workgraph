# SPDX-License-Identifier: Apache-2.0
"""scripts/install-git-hooks.sh: reinstall workgraph on every `git pull`,
including a pull that brings nothing, and never on commit/fetch/checkout."""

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


def test_other_operations_do_not_install(clone: tuple[Path, Path, Path]) -> None:
    _up, down, log = clone
    assert _run(log, down, "commit", "-q", "--allow-empty", "-m", "x") == []
    assert _run(log, down, "fetch", "-q") == []
    assert _run(log, down, "checkout", "-q", "-b", "feat") == []
    assert _run(log, down, "commit", "-q", "--amend", "--allow-empty", "-m", "y") == []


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
