# SPDX-License-Identifier: Apache-2.0
"""Schema tests for ADR-0032 Phase 8: environments + datasources tables.

Schema only in this pass (no scanner / store classes yet) — see ADR-0032
Consequences and the Phase 8 entry in CROSS_REPO_ROADMAP.md. These tests
pin down the migration shape (columns, uniqueness, cascade delete) so a
later scanner/store implementation has a contract to build against.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest

from workgraph.db import Database, Migrator, utcnow_iso


def _migrated_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    return db


def test_migrate_reaches_version_9(tmp_path: Path) -> None:
    db = _migrated_db(tmp_path)
    assert Migrator(db).current_version() >= 9
    db.close()


def test_environments_and_members_round_trip(tmp_path: Path) -> None:
    db = _migrated_db(tmp_path)
    now = utcnow_iso()
    env_id = str(uuid4())
    db.execute(
        "INSERT INTO environments (id, name, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)",
        (env_id, "DE", now, now),
    )
    db.execute(
        "INSERT INTO environment_members "
        "(environment_id, repo_key, expected_branch, added_at) "
        "VALUES (?, ?, ?, ?)",
        (env_id, "/repos/campaign-dps-de", "CDPS-DE", now),
    )
    db.execute(
        "INSERT INTO environment_members "
        "(environment_id, repo_key, expected_branch, added_at) "
        "VALUES (?, ?, ?, ?)",
        (env_id, "/repos/binder-de", "Binder-DE", now),
    )
    rows = db.fetchall(
        "SELECT repo_key, expected_branch FROM environment_members "
        "WHERE environment_id = ? ORDER BY repo_key",
        (env_id,),
    )
    assert [dict(r) for r in rows] == [
        {"repo_key": "/repos/binder-de", "expected_branch": "Binder-DE"},
        {"repo_key": "/repos/campaign-dps-de", "expected_branch": "CDPS-DE"},
    ]
    db.close()


def test_environment_members_cascade_delete(tmp_path: Path) -> None:
    db = _migrated_db(tmp_path)
    now = utcnow_iso()
    env_id = str(uuid4())
    db.execute(
        "INSERT INTO environments (id, name, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)",
        (env_id, "MTV", now, now),
    )
    db.execute(
        "INSERT INTO environment_members "
        "(environment_id, repo_key, expected_branch, added_at) "
        "VALUES (?, ?, ?, ?)",
        (env_id, "/repos/campaign-dps-mtv", "CDPS-MTV", now),
    )
    db.execute("DELETE FROM environments WHERE id = ?", (env_id,))
    rows = db.fetchall(
        "SELECT * FROM environment_members WHERE environment_id = ?", (env_id,)
    )
    assert rows == []
    db.close()


def test_datasources_identity_key_unique(tmp_path: Path) -> None:
    db = _migrated_db(tmp_path)
    now = utcnow_iso()
    db.execute(
        "INSERT INTO datasources (id, kind, name, identity_key, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            str(uuid4()),
            "mongo_collection",
            "campaigns",
            "mongo-prod.internal/campaign::campaigns",
            now,
        ),
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO datasources (id, kind, name, identity_key, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                str(uuid4()),
                "mongo_collection",
                "campaigns",
                "mongo-prod.internal/campaign::campaigns",  # same identity_key
                now,
            ),
        )
    db.close()


def test_datasource_references_round_trip_and_cascade(tmp_path: Path) -> None:
    db = _migrated_db(tmp_path)
    now = utcnow_iso()
    ds_id = str(uuid4())
    db.execute(
        "INSERT INTO datasources (id, kind, name, identity_key, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            ds_id,
            "mongo_collection",
            "campaigns",
            "mongo-prod.internal/campaign::campaigns",
            now,
        ),
    )
    db.execute(
        "INSERT INTO datasource_references "
        "(id, datasource_id, repo_key, symbol_ref, evidence, computed_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            str(uuid4()),
            ds_id,
            "/repos/binder-mtv",
            "CampaignDocument.java:42",
            "{}",
            now,
        ),
    )
    db.execute(
        "INSERT INTO datasource_references "
        "(id, datasource_id, repo_key, symbol_ref, evidence, computed_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            str(uuid4()),
            ds_id,
            "/repos/campaign-dps-mtv",
            "CampaignResponseDTO.java:17",
            "{}",
            now,
        ),
    )
    refs = db.fetchall(
        "SELECT repo_key, symbol_ref FROM datasource_references "
        "WHERE datasource_id = ? ORDER BY repo_key",
        (ds_id,),
    )
    assert len(refs) == 2

    db.execute("DELETE FROM datasources WHERE id = ?", (ds_id,))
    remaining = db.fetchall(
        "SELECT * FROM datasource_references WHERE datasource_id = ?", (ds_id,)
    )
    assert remaining == []
    db.close()


def test_datasource_references_unique_per_repo_symbol(tmp_path: Path) -> None:
    db = _migrated_db(tmp_path)
    now = utcnow_iso()
    ds_id = str(uuid4())
    db.execute(
        "INSERT INTO datasources (id, kind, name, identity_key, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            ds_id,
            "kafka_topic",
            "campaign-events",
            "broker.internal::campaign-events",
            now,
        ),
    )
    args = (
        str(uuid4()),
        ds_id,
        "/repos/binder-mtv",
        "EventPublisher.java:9",
        "{}",
        now,
    )
    db.execute(
        "INSERT INTO datasource_references "
        "(id, datasource_id, repo_key, symbol_ref, evidence, computed_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        args,
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO datasource_references "
            "(id, datasource_id, repo_key, symbol_ref, evidence, computed_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (str(uuid4()), *args[1:]),  # same (datasource_id, repo_key, symbol_ref)
        )
    db.close()
