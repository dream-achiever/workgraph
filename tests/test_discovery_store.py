# SPDX-License-Identifier: Apache-2.0
"""Tests for repository store move/delete semantics."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers_discovery import make_git_repo
from workgraph.db import Database, Migrator
from workgraph.discovery.models import DiscoveredRepo, RepoStatus, fingerprint_git_dir
from workgraph.discovery.store import RepoStore


def test_get_missing_raises(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    store = RepoStore(db)
    with pytest.raises(KeyError):
        store.get("nope")
    db.close()


def test_upsert_and_mark_missing(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    store = RepoStore(db)
    discovered = make_git_repo(tmp_path / "repo")
    repo = store.upsert_discovered(discovered)
    assert repo.status == RepoStatus.ACTIVE
    again = store.upsert_discovered(discovered)
    assert again.id == repo.id
    store.mark_missing(repo.id)
    assert store.get(repo.id).status == RepoStatus.MISSING
    db.close()


def test_relocate_by_fingerprint(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    store = RepoStore(db)
    old = tmp_path / "old"
    discovered = make_git_repo(old)
    repo = store.upsert_discovered(discovered)
    store.mark_missing(repo.id)

    new = tmp_path / "new"
    old.rename(new)
    git_dir = (new / ".git").resolve()
    relocated = DiscoveredRepo(
        path=new.resolve(),
        git_dir=git_dir,
        fingerprint=fingerprint_git_dir(git_dir),
    )
    updated = store.upsert_discovered(relocated)
    assert updated.id == repo.id
    assert updated.path == new.resolve()
    assert updated.status == RepoStatus.ACTIVE
    db.close()
