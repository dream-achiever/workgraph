# SPDX-License-Identifier: Apache-2.0
"""Suggestions must never silently become persisted groups."""

from __future__ import annotations

from pathlib import Path

from helpers_discovery import make_git_repo
from workgraph.__main__ import main
from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, suggest_groups
from workgraph.discovery.store import RepoStore


def test_suggest_groups_never_writes(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    repos = RepoStore(db)
    groups = RepoGroupStore(db)
    parent = tmp_path / "cluster"
    repos.upsert_discovered(make_git_repo(parent / "one"))
    repos.upsert_discovered(make_git_repo(parent / "two"))
    assert groups.list_groups() == []
    suggestions = suggest_groups(repos.list_repos())
    assert suggestions  # suggestions appear
    assert groups.list_groups() == []  # still nothing written
    db.close()


def test_cli_suggest_does_not_create_group(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n',
        encoding="utf-8",
    )
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    repos = RepoStore(db)
    parent = tmp_path / "apps"
    repos.upsert_discovered(make_git_repo(parent / "a"))
    repos.upsert_discovered(make_git_repo(parent / "b"))
    db.close()

    assert main(["repos", "group", "suggest", "--config", str(config)]) == 0
    db2 = Database(data / "workgraph.sqlite3")
    assert RepoGroupStore(db2).list_groups() == []
    db2.close()


def test_cli_accept_without_confirm_refuses(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n',
        encoding="utf-8",
    )
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    repos = RepoStore(db)
    parent = tmp_path / "apps"
    repos.upsert_discovered(make_git_repo(parent / "a"))
    repos.upsert_discovered(make_git_repo(parent / "b"))
    db.close()

    rc = main(["repos", "group", "accept", "apps", "--config", str(config)])
    assert rc == 1
    db2 = Database(data / "workgraph.sqlite3")
    assert RepoGroupStore(db2).list_groups() == []
    db2.close()
