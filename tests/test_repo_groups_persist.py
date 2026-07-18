# SPDX-License-Identifier: Apache-2.0
"""Repo groups survive process/daemon-style restart (SQLite durability)."""

from __future__ import annotations

from pathlib import Path

from helpers_discovery import make_git_repo
from workgraph.config import AppConfig
from workgraph.db import Database
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.framework import build_container
from workgraph.workers import WorkerPool


def test_group_survives_container_restart(tmp_path: Path) -> None:
    """Simulate daemon restart: new process opens the same data_dir SQLite."""
    data_dir = tmp_path / "data"
    config = AppConfig(data_dir=data_dir)
    db_path = data_dir / "workgraph.sqlite3"

    c1 = build_container(config=config, configure_logs=False)
    db1 = c1.resolve(Database)
    store1 = RepoGroupStore(db1)
    group = store1.create("campaign")
    repo_a = make_git_repo(tmp_path / "svc-a")
    repo_b = make_git_repo(tmp_path / "svc-b")
    store1.add_member("campaign", repo_key_for_path(repo_a.path))
    store1.add_member("campaign", repo_key_for_path(repo_b.path))
    group_id = group.id
    c1.resolve(WorkerPool).shutdown(wait=False)
    db1.close()

    c2 = build_container(config=config, configure_logs=False)
    db2 = c2.resolve(Database)
    assert db2.path == db_path
    store2 = RepoGroupStore(db2)
    restored = store2.get_by_name("campaign")
    assert restored is not None
    assert restored.id == group_id
    members = store2.list_members("campaign")
    assert len(members) == 2
    keys = {m.repo_key for m in members}
    assert repo_key_for_path(repo_a.path) in keys
    assert repo_key_for_path(repo_b.path) in keys
    c2.resolve(WorkerPool).shutdown(wait=False)
    db2.close()
