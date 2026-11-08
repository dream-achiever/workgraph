# SPDX-License-Identifier: Apache-2.0
"""Tests for cross-repo edge staleness (``workgraph graph deps``/``coupling``)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore
from workgraph.graph.staleness import group_edges_stale
from workgraph.graph.store import CrossRepoEdgeStore

_OPEN: list[Database] = []


@pytest.fixture(autouse=True)
def _close_databases() -> Iterator[None]:
    """Close every database ``_db`` opened. An unclosed connection is
    finalised during whichever later test runs the garbage collector, and
    pytest then fails *that* test (the order-dependent flake of plan E5)."""
    yield
    while _OPEN:
        _OPEN.pop().close()


def _db(tmp_path: Path) -> tuple[Database, RepoGroupStore, CrossRepoEdgeStore]:
    db = Database(tmp_path / "db.sqlite3")
    _OPEN.append(db)
    assert Migrator(db).migrate() >= 6
    return db, RepoGroupStore(db), CrossRepoEdgeStore(db)


def _seed_edges(edges: CrossRepoEdgeStore, group_id: str) -> None:
    edges.replace_group_edges(
        group_id,
        [
            (
                "shared_dependency",
                "repo-a",
                "com.example:lib",
                "repo-b",
                "com.example:lib",
                1.0,
                {},
            )
        ],
    )


def _source_boundary(computed_at: str) -> float:
    """Mirror ``group_edges_stale``'s own tzinfo handling exactly.

    A tz-aware ``computed_at`` has its offset discarded (``replace(tzinfo=None)``)
    before ``.timestamp()`` runs, so the resulting epoch depends on the test
    host's local timezone, not the string's real offset. Tests that pin an
    mtime relative to ``computed_at`` must derive the boundary this same way
    to get a host-independent, correct expectation.
    """
    computed = datetime.fromisoformat(computed_at)
    if computed.tzinfo is not None:
        computed = computed.replace(tzinfo=None)
    return computed.timestamp()


def test_group_not_found_is_stale(tmp_path: Path) -> None:
    _, groups, edges = _db(tmp_path)
    assert group_edges_stale(groups, edges, "does-not-exist") is True


def test_group_with_no_edges_is_stale(tmp_path: Path) -> None:
    _, groups, edges = _db(tmp_path)
    groups.create("g1")
    assert group_edges_stale(groups, edges, "g1") is True


def test_no_newer_inputs_is_not_stale(tmp_path: Path) -> None:
    _, groups, edges = _db(tmp_path)
    group = groups.create("g1")
    member = tmp_path / "repo-a"
    member.mkdir()
    (member / "pyproject.toml").write_text("[project]\nname = 'a'\n")
    groups.add_member("g1", str(member))
    _seed_edges(edges, group.id)

    latest = edges.latest_computed_at(group.id)
    assert latest is not None
    boundary = _source_boundary(latest)
    os.utime(member / "pyproject.toml", (boundary - 5, boundary - 5))

    assert group_edges_stale(groups, edges, "g1") is False


def test_manifest_touched_after_correlate_is_stale(tmp_path: Path) -> None:
    _, groups, edges = _db(tmp_path)
    group = groups.create("g1")
    member = tmp_path / "repo-a"
    member.mkdir()
    manifest = member / "pyproject.toml"
    manifest.write_text("[project]\nname = 'a'\n")
    groups.add_member("g1", str(member))
    _seed_edges(edges, group.id)

    latest = edges.latest_computed_at(group.id)
    assert latest is not None
    boundary = _source_boundary(latest)
    os.utime(manifest, (boundary + 5, boundary + 5))

    assert group_edges_stale(groups, edges, "g1") is True


def test_config_file_touched_after_correlate_is_stale(tmp_path: Path) -> None:
    _, groups, edges = _db(tmp_path)
    group = groups.create("g1")
    member = tmp_path / "repo-a"
    member.mkdir()
    config = member / "application.yml"
    config.write_text("key: value\n")
    groups.add_member("g1", str(member))
    _seed_edges(edges, group.id)

    latest = edges.latest_computed_at(group.id)
    assert latest is not None
    boundary = _source_boundary(latest)
    os.utime(config, (boundary + 5, boundary + 5))

    assert group_edges_stale(groups, edges, "g1") is True


def test_malformed_computed_at_is_stale(tmp_path: Path) -> None:
    """Fail-safe path: an unparseable ``computed_at`` is treated as stale."""
    db, groups, edges = _db(tmp_path)
    group = groups.create("g1")
    _seed_edges(edges, group.id)
    db.execute(
        "UPDATE cross_repo_edges SET computed_at = ? WHERE group_id = ?",
        ("not-a-timestamp", group.id),
    )

    assert group_edges_stale(groups, edges, "g1") is True


def test_missing_member_path_is_skipped_without_raising(tmp_path: Path) -> None:
    _, groups, edges = _db(tmp_path)
    group = groups.create("g1")
    groups.add_member("g1", str(tmp_path / "does-not-exist"))
    _seed_edges(edges, group.id)

    assert group_edges_stale(groups, edges, "g1") is False


def test_naive_computed_at_compares_as_local_time(tmp_path: Path) -> None:
    db, groups, edges = _db(tmp_path)
    group = groups.create("g1")
    member = tmp_path / "repo-a"
    member.mkdir()
    manifest = member / "pyproject.toml"
    manifest.write_text("[project]\nname = 'a'\n")
    groups.add_member("g1", str(member))
    _seed_edges(edges, group.id)
    db.execute(
        "UPDATE cross_repo_edges SET computed_at = ? WHERE group_id = ?",
        ("2026-01-01T12:00:00", group.id),
    )

    boundary = _source_boundary("2026-01-01T12:00:00")
    os.utime(manifest, (boundary - 5, boundary - 5))
    assert group_edges_stale(groups, edges, "g1") is False

    os.utime(manifest, (boundary + 5, boundary + 5))
    assert group_edges_stale(groups, edges, "g1") is True


def test_tz_aware_computed_at_is_stripped_naively_then_compared_as_local_time(
    tmp_path: Path,
) -> None:
    """Pins the current comparison rule down to its exact (latent-bug) shape:
    ``group_edges_stale`` discards a tz-aware ``computed_at``'s UTC offset via
    ``replace(tzinfo=None)`` rather than converting to local time first, then
    compares the surviving *wall-clock* numbers against ``st_mtime`` as if
    they were already local time. A manifest mtime set to straddle that
    naively-interpreted boundary — not the true tz-aware instant — proves the
    comparison is done exactly this way, on any host regardless of its local
    timezone.
    """
    db, groups, edges = _db(tmp_path)
    group = groups.create("g1")
    member = tmp_path / "repo-a"
    member.mkdir()
    manifest = member / "pyproject.toml"
    manifest.write_text("[project]\nname = 'a'\n")
    groups.add_member("g1", str(member))
    _seed_edges(edges, group.id)

    tz_aware_computed_at = "2026-01-01T12:00:00+05:00"
    db.execute(
        "UPDATE cross_repo_edges SET computed_at = ? WHERE group_id = ?",
        (tz_aware_computed_at, group.id),
    )

    boundary = _source_boundary(tz_aware_computed_at)

    os.utime(manifest, (boundary - 5, boundary - 5))
    assert group_edges_stale(groups, edges, "g1") is False

    os.utime(manifest, (boundary + 5, boundary + 5))
    assert group_edges_stale(groups, edges, "g1") is True
