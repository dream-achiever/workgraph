# SPDX-License-Identifier: Apache-2.0
"""Tests for git-dir watchers."""

from __future__ import annotations

import time
from pathlib import Path

from helpers_discovery import make_git_repo
from workgraph.discovery.watcher import ManualGitStateWatch, WatchdogGitStateWatch


def test_manual_watch_filters() -> None:
    watch = ManualGitStateWatch()
    seen: list[str] = []
    watch.watch("r1", Path("/tmp"), lambda _id, rel: seen.append(rel))
    watch.emit("r1", "config")
    watch.emit("r1", "index")  # observe-only — must not fire callback
    watch.emit("r1", "HEAD")
    assert seen == ["HEAD"]
    watch.unwatch("r1")
    watch.emit("r1", "HEAD")
    assert seen == ["HEAD"]
    watch.close()


def test_manual_watch_ignores_index_for_jobs(tmp_path: Path) -> None:
    """Index touches must not surface as primary git-change callbacks."""
    watch = ManualGitStateWatch()
    seen: list[str] = []
    watch.watch("r1", tmp_path, lambda _id, rel: seen.append(rel))
    watch.emit("r1", "index")
    watch.emit("r1", "refs/heads/main")
    assert seen == ["refs/heads/main"]
    watch.close()


def test_watchdog_sees_head_change(tmp_path: Path) -> None:
    repo = make_git_repo(tmp_path / "r")
    watch = WatchdogGitStateWatch()
    seen: list[str] = []
    watch.watch(repo.path.name, repo.git_dir, lambda _id, rel: seen.append(rel))
    try:
        (repo.git_dir / "HEAD").write_text(
            "ref: refs/heads/feature\n", encoding="utf-8"
        )
        deadline = time.time() + 3
        while not seen and time.time() < deadline:
            time.sleep(0.05)
        assert any(item == "HEAD" or item.startswith("refs/") for item in seen)
    finally:
        watch.close()


def test_watchdog_index_touch_does_not_callback(tmp_path: Path) -> None:
    repo = make_git_repo(tmp_path / "r")
    watch = WatchdogGitStateWatch()
    seen: list[str] = []
    watch.watch(repo.path.name, repo.git_dir, lambda _id, rel: seen.append(rel))
    try:
        (repo.git_dir / "index").write_bytes(b"DIRC\x00\x00\x00\x02")
        time.sleep(0.4)
        assert "index" not in seen
        (repo.git_dir / "refs" / "heads" / "main").write_text(
            "a" * 40 + "\n", encoding="utf-8"
        )
        deadline = time.time() + 3
        while not any(s.startswith("refs/") for s in seen) and time.time() < deadline:
            time.sleep(0.05)
        assert any(s.startswith("refs/") for s in seen)
        assert "index" not in seen
    finally:
        watch.close()
