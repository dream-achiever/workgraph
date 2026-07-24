# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for discovery tests (no ``git`` binary required)."""

from __future__ import annotations

from pathlib import Path

from workgraph.discovery.models import DiscoveredRepo, fingerprint_git_dir


def make_git_repo(path: Path) -> DiscoveredRepo:
    """Create a minimal regular git working tree layout for tests."""
    path.mkdir(parents=True, exist_ok=True)
    git = path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "refs" / "heads" / "main").write_text("0" * 40 + "\n", encoding="utf-8")
    (git / "objects").mkdir()
    (git / "index").write_bytes(b"DIRC")
    git_dir = git.resolve()
    return DiscoveredRepo(
        path=path.resolve(),
        git_dir=git_dir,
        fingerprint=fingerprint_git_dir(git_dir),
    )


def make_git_repo_on_branch(path: Path, branch: str) -> DiscoveredRepo:
    """Like :func:`make_git_repo` but ``HEAD`` names ``branch`` (no git binary)."""
    path.mkdir(parents=True, exist_ok=True)
    git = path / ".git"
    git.mkdir()
    (git / "HEAD").write_text(f"ref: refs/heads/{branch}\n", encoding="utf-8")
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "refs" / "heads" / branch).write_text("0" * 40 + "\n", encoding="utf-8")
    (git / "objects").mkdir()
    (git / "index").write_bytes(b"DIRC")
    git_dir = git.resolve()
    return DiscoveredRepo(
        path=path.resolve(),
        git_dir=git_dir,
        fingerprint=fingerprint_git_dir(git_dir),
    )


def make_worktree_repo(path: Path, real_git_dir: Path) -> DiscoveredRepo:
    """Create a worktree-style ``.git`` file pointing at ``real_git_dir``."""
    path.mkdir(parents=True, exist_ok=True)
    real_git_dir.mkdir(parents=True, exist_ok=True)
    (real_git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (path / ".git").write_text(f"gitdir: {real_git_dir}\n", encoding="utf-8")
    git_dir = real_git_dir.resolve()
    return DiscoveredRepo(
        path=path.resolve(),
        git_dir=git_dir,
        fingerprint=fingerprint_git_dir(git_dir),
    )
