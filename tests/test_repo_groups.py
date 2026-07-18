# SPDX-License-Identifier: Apache-2.0
"""Unit tests for repo group store (Phase 1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers_discovery import make_git_repo
from workgraph.db import Database, Migrator
from workgraph.discovery.groups import (
    RepoGroupStore,
    accept_suggestion,
    remote_namespace,
    repo_key_for_path,
    suggest_groups,
)
from workgraph.discovery.models import RepoStatus
from workgraph.discovery.store import RepoStore


def _store(tmp_path: Path) -> tuple[Database, RepoGroupStore]:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    return db, RepoGroupStore(db)


def test_create_add_list(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    group = store.create("campaign")
    assert group.name == "campaign"
    assert store.get_by_name("campaign") is not None
    a = make_git_repo(tmp_path / "a")
    b = make_git_repo(tmp_path / "b")
    store.add_member("campaign", repo_key_for_path(a.path))
    store.add_member("campaign", repo_key_for_path(b.path))
    members = store.list_members("campaign")
    assert len(members) == 2
    keys = {m.repo_key for m in members}
    assert repo_key_for_path(a.path) in keys
    assert repo_key_for_path(b.path) in keys
    # idempotent add
    store.add_member("campaign", repo_key_for_path(a.path))
    assert len(store.list_members("campaign")) == 2
    db.close()


def test_create_duplicate_raises(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    store.create("g")
    with pytest.raises(ValueError, match="already exists"):
        store.create("g")
    db.close()


def test_add_unknown_group_raises(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    with pytest.raises(KeyError):
        store.add_member("missing", "/tmp/x")
    db.close()


def test_migration_creates_tables(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    assert Migrator(db).migrate() >= 5
    rows = db.fetchall(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'repo_group%'"
    )
    names = {str(r["name"]) for r in rows}
    assert "repo_groups" in names
    assert "repo_group_members" in names
    db.close()


def test_remote_namespace_parsers() -> None:
    assert remote_namespace("git@github.com:acme/app.git") == "github.com/acme"
    assert (
        remote_namespace("https://github.com/acme/app.git") == "github.com/acme"
    )
    assert (
        remote_namespace("ssh://git@gitlab.com/acme/app.git") == "gitlab.com/acme"
    )


def test_suggest_parent_dir(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    repos = RepoStore(db)
    parent = tmp_path / "monorepo-root"
    a = repos.upsert_discovered(make_git_repo(parent / "svc-a"))
    b = repos.upsert_discovered(make_git_repo(parent / "svc-b"))
    assert a.status == RepoStatus.ACTIVE
    suggestions = suggest_groups(repos.list_repos())
    parent_sugs = [s for s in suggestions if s.kind == "parent_dir"]
    assert len(parent_sugs) == 1
    assert parent_sugs[0].label == "monorepo-root"
    assert len(parent_sugs[0].member_paths) == 2
    assert {p.name for p in parent_sugs[0].member_paths} == {"svc-a", "svc-b"}
    assert b.id  # used
    db.close()


def test_accept_requires_confirm(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    repos = RepoStore(db)
    parent = tmp_path / "bundle"
    repos.upsert_discovered(make_git_repo(parent / "x"))
    repos.upsert_discovered(make_git_repo(parent / "y"))
    sug = suggest_groups(repos.list_repos())[0]
    with pytest.raises(ValueError, match="without confirm"):
        accept_suggestion(store, sug, confirm=False)
    assert store.list_groups() == []
    group = accept_suggestion(store, sug, confirm=True)
    assert group.name == sug.label
    assert len(store.list_members(group.name)) == 2
    db.close()
