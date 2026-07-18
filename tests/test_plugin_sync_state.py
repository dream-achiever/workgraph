# SPDX-License-Identifier: Apache-2.0
"""Tests for plugin_sync_state persistence and fingerprint identity."""

from __future__ import annotations

import shutil
from pathlib import Path

from workgraph.db import Database, Migrator
from workgraph.plugins.sync_state import (
    MemoryPluginSyncStateStore,
    SqlitePluginSyncStateStore,
)


def test_sqlite_sync_state_roundtrip(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    assert Migrator(db).migrate() >= 4
    store = SqlitePluginSyncStateStore(db)
    repo = tmp_path / "repo"
    repo.mkdir()
    assert store.get_last_synced_sha(repo, "graphify") is None
    store.set_last_synced_sha(repo, "graphify", "deadbeef")
    assert store.get_last_synced_sha(repo, "graphify") == "deadbeef"
    store.set_last_synced_sha(repo, "graphify", "cafebabe")
    assert store.get_last_synced_sha(repo, "graphify") == "cafebabe"
    assert store.get_last_synced_sha(repo, "codegraph") is None
    db.close()


def test_fingerprint_key_survives_rename(tmp_path: Path) -> None:
    """Same .git inode after rename → same sync-state key as RepoStore."""
    src = tmp_path / "a"
    src.mkdir()
    git = src / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    store = MemoryPluginSyncStateStore()
    store.set_last_synced_sha(src, "graphify", "abc123")

    dest = tmp_path / "b"
    shutil.move(str(src), str(dest))
    assert store.get_last_synced_sha(dest, "graphify") == "abc123"
