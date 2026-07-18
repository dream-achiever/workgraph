# SPDX-License-Identifier: Apache-2.0
"""Framework wiring for discovery."""

from __future__ import annotations

from pathlib import Path

from helpers_discovery import make_git_repo
from workgraph.config import AppConfig, DiscoveryConfig
from workgraph.db import Database
from workgraph.discovery import DiscoveryService, ManualGitStateWatch, RepoStore
from workgraph.framework import build_container
from workgraph.scheduler import RepoWorkScheduler


def test_build_container_starts_discovery(tmp_path: Path) -> None:
    root = tmp_path / "src"
    make_git_repo(root / "app")
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(roots=(root,), debounce_ms=10),
    )
    container = build_container(
        config=config,
        database_path=tmp_path / "db.sqlite3",
        git_watch=ManualGitStateWatch(),
        start_discovery=True,
        configure_logs=False,
    )
    repos = container.resolve(RepoStore)
    assert len(repos.list_repos()) == 1
    assert container.resolve(RepoWorkScheduler) is not None
    container.resolve(DiscoveryService).stop()
    container.resolve(Database).close()
