# SPDX-License-Identifier: Apache-2.0
"""ADR-0032 Surface B: EnvironmentStore, suggest/accept (never auto-apply)."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers_discovery import make_git_repo, make_git_repo_on_branch
from workgraph.__main__ import main
from workgraph.db import Database, Migrator
from workgraph.discovery.environments import (
    EnvironmentStore,
    accept_environment_suggestion,
    branch_suffix,
    find_environment_suggestion,
    suggest_environments,
)
from workgraph.discovery.store import RepoStore

# --- EnvironmentStore --------------------------------------------------


def test_environment_store_round_trip(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = EnvironmentStore(db)
    env = store.create("MTV")
    store.add_member("MTV", "/repos/binder-mtv", "Binder-MTV")
    store.add_member("MTV", "/repos/campaign-dps-mtv", "CDPS-MTV")
    members = store.list_members("MTV")
    assert {(m.repo_key, m.expected_branch) for m in members} == {
        ("/repos/binder-mtv", "Binder-MTV"),
        ("/repos/campaign-dps-mtv", "CDPS-MTV"),
    }
    assert store.get(env.id).name == "MTV"
    db.close()


def test_environment_ids_for_repo_overlap_detects_pairing(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = EnvironmentStore(db)
    store.create("MTV")
    store.add_member("MTV", "/repos/binder-mtv", "Binder-MTV")
    store.add_member("MTV", "/repos/campaign-dps-mtv", "CDPS-MTV")
    store.create("DE")
    store.add_member("DE", "/repos/binder-de", "Binder-DE")

    mtv_a = store.environment_ids_for_repo("/repos/binder-mtv")
    mtv_b = store.environment_ids_for_repo("/repos/campaign-dps-mtv")
    de = store.environment_ids_for_repo("/repos/binder-de")
    assert mtv_a and mtv_a == mtv_b
    assert not (mtv_a & de)
    db.close()


def test_environment_create_duplicate_name_rejected(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = EnvironmentStore(db)
    store.create("MTV")
    with pytest.raises(ValueError, match="already exists"):
        store.create("MTV")
    db.close()


# --- branch_suffix / suggest_environments -------------------------------


def test_branch_suffix_extraction() -> None:
    assert branch_suffix("Binder-MTV") == "MTV"
    assert branch_suffix("CDPS-DE") == "DE"
    assert branch_suffix("main") is None
    assert branch_suffix("feature/foo") is None  # no -/_ suffix segment


def test_suggest_environments_clusters_different_origin_by_branch_suffix(
    tmp_path: Path,
) -> None:
    binder_mtv = make_git_repo_on_branch(tmp_path / "binder-mtv", "Binder-MTV")
    dps_mtv = make_git_repo_on_branch(tmp_path / "campaign-dps-mtv", "CDPS-MTV")
    binder_de = make_git_repo_on_branch(tmp_path / "binder-de", "Binder-DE")
    dps_de = make_git_repo_on_branch(tmp_path / "campaign-dps-de", "CDPS-DE")

    db = Database(tmp_path / "data" / "t.sqlite3")
    Migrator(db).migrate()
    repo_store = RepoStore(db)
    for r in (binder_mtv, dps_mtv, binder_de, dps_de):
        repo_store.upsert_discovered(r)

    suggestions = suggest_environments(repo_store.list_repos())
    by_label = {s.label: s for s in suggestions}
    assert set(by_label) == {"MTV", "DE"}

    mtv = by_label["MTV"]
    assert mtv.suggestion_id == "branch_suffix:MTV"
    assert sorted(p.name for p in mtv.member_paths) == [
        "binder-mtv",
        "campaign-dps-mtv",
    ]
    assert set(mtv.branches) == {"Binder-MTV", "CDPS-MTV"}
    db.close()


def test_suggest_environments_never_writes(tmp_path: Path) -> None:
    make_git_repo_on_branch(tmp_path / "binder-mtv", "Binder-MTV")
    make_git_repo_on_branch(tmp_path / "campaign-dps-mtv", "CDPS-MTV")
    db = Database(tmp_path / "data" / "t.sqlite3")
    Migrator(db).migrate()
    repo_store = RepoStore(db)
    for r in (
        make_git_repo(tmp_path / "unused"),
    ):  # sanity: unrelated repo present too
        repo_store.upsert_discovered(r)
    envs = EnvironmentStore(db)
    before = envs.list_environments()
    suggest_environments(repo_store.list_repos())
    assert envs.list_environments() == before
    db.close()


def test_suggest_environments_excludes_single_member_clusters(
    tmp_path: Path,
) -> None:
    """Only one repo on a -QA suffix: no suggestion (mirrors group suggest's
    "needs >= 2" gate)."""
    binder_mtv = make_git_repo_on_branch(tmp_path / "binder-mtv", "Binder-MTV")
    lonely = make_git_repo_on_branch(tmp_path / "svc-qa", "svc-QA")
    db = Database(tmp_path / "data" / "t.sqlite3")
    Migrator(db).migrate()
    repo_store = RepoStore(db)
    repo_store.upsert_discovered(binder_mtv)
    repo_store.upsert_discovered(lonely)
    suggestions = suggest_environments(repo_store.list_repos())
    assert suggestions == []
    db.close()


def test_accept_environment_suggestion_requires_confirm(tmp_path: Path) -> None:
    binder_mtv = make_git_repo_on_branch(tmp_path / "binder-mtv", "Binder-MTV")
    dps_mtv = make_git_repo_on_branch(tmp_path / "campaign-dps-mtv", "CDPS-MTV")
    db = Database(tmp_path / "data" / "t.sqlite3")
    Migrator(db).migrate()
    repo_store = RepoStore(db)
    repo_store.upsert_discovered(binder_mtv)
    repo_store.upsert_discovered(dps_mtv)
    envs = EnvironmentStore(db)
    suggestions = suggest_environments(repo_store.list_repos())
    suggestion = find_environment_suggestion(suggestions, "branch_suffix:MTV")
    assert suggestion is not None
    with pytest.raises(ValueError, match="confirm=True"):
        accept_environment_suggestion(envs, suggestion, confirm=False)
    assert envs.list_environments() == []
    db.close()


def test_accept_environment_suggestion_writes_members_with_branches(
    tmp_path: Path,
) -> None:
    binder_mtv = make_git_repo_on_branch(tmp_path / "binder-mtv", "Binder-MTV")
    dps_mtv = make_git_repo_on_branch(tmp_path / "campaign-dps-mtv", "CDPS-MTV")
    db = Database(tmp_path / "data" / "t.sqlite3")
    Migrator(db).migrate()
    repo_store = RepoStore(db)
    repo_store.upsert_discovered(binder_mtv)
    repo_store.upsert_discovered(dps_mtv)
    envs = EnvironmentStore(db)
    suggestions = suggest_environments(repo_store.list_repos())
    suggestion = find_environment_suggestion(suggestions, "branch_suffix:MTV")
    assert suggestion is not None
    env = accept_environment_suggestion(envs, suggestion, confirm=True)
    assert env.name == "MTV"
    members = {m.repo_key: m.expected_branch for m in envs.list_members("MTV")}
    assert members == {
        str(binder_mtv.path): "Binder-MTV",
        str(dps_mtv.path): "CDPS-MTV",
    }
    db.close()


# --- CLI -----------------------------------------------------------------


def test_cli_environment_suggest_does_not_create_environment(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8"
    )
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    repo_store = RepoStore(db)
    repo_store.upsert_discovered(
        make_git_repo_on_branch(tmp_path / "binder-mtv", "Binder-MTV")
    )
    repo_store.upsert_discovered(
        make_git_repo_on_branch(tmp_path / "campaign-dps-mtv", "CDPS-MTV")
    )
    db.close()

    rc = main(
        ["repos", "environment", "suggest", "--config", str(config)]
    )
    assert rc == 0
    db2 = Database(data / "workgraph.sqlite3")
    assert EnvironmentStore(db2).list_environments() == []
    db2.close()


def test_cli_environment_add_without_confirm_refuses(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8"
    )
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    repo_store = RepoStore(db)
    repo_store.upsert_discovered(
        make_git_repo_on_branch(tmp_path / "binder-mtv", "Binder-MTV")
    )
    repo_store.upsert_discovered(
        make_git_repo_on_branch(tmp_path / "campaign-dps-mtv", "CDPS-MTV")
    )
    db.close()

    rc = main(
        ["repos", "environment", "add", "branch_suffix:MTV", "--config", str(config)]
    )
    assert rc == 1
    db2 = Database(data / "workgraph.sqlite3")
    assert EnvironmentStore(db2).list_environments() == []
    db2.close()


def test_cli_environment_add_with_confirm_creates_environment(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8"
    )
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    repo_store = RepoStore(db)
    repo_store.upsert_discovered(
        make_git_repo_on_branch(tmp_path / "binder-mtv", "Binder-MTV")
    )
    repo_store.upsert_discovered(
        make_git_repo_on_branch(tmp_path / "campaign-dps-mtv", "CDPS-MTV")
    )
    db.close()

    rc = main(
        [
            "repos",
            "environment",
            "add",
            "branch_suffix:MTV",
            "--confirm",
            "--config",
            str(config),
        ]
    )
    assert rc == 0
    db2 = Database(data / "workgraph.sqlite3")
    envs = EnvironmentStore(db2)
    assert [e.name for e in envs.list_environments()] == ["MTV"]
    assert len(envs.list_members("MTV")) == 2
    db2.close()
