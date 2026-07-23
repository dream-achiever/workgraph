# SPDX-License-Identifier: Apache-2.0
"""ADR-0032 Surface A: generation-based atomic cross_repo_edges publish.

Minimal wiring tests only (Phase 8 schema pass) — confirms
``CrossRepoEdgeStore.replace_group_edges`` bumps ``repo_groups.generation``
and stamps every published row atomically, and that ``correlate_group`` /
``list_for_group`` (the read path ``build_blast_radius`` uses) carry the new
column through unmodified. Full MCP-call generation *pinning* is deferred
follow-up work per ADR-0032 Consequences.
"""

from __future__ import annotations

from pathlib import Path

from helpers_discovery import make_git_repo
from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.correlate import correlate_group
from workgraph.graph.models import EDGE_TYPE_SHARED_DEPENDENCY
from workgraph.graph.store import CrossRepoEdgeStore


def _db(tmp_path: Path) -> tuple[Database, RepoGroupStore, CrossRepoEdgeStore]:
    db = Database(tmp_path / "db.sqlite3")
    assert Migrator(db).migrate() >= 7
    return db, RepoGroupStore(db), CrossRepoEdgeStore(db)


def test_replace_group_edges_bumps_generation_atomically(tmp_path: Path) -> None:
    db, groups, edges = _db(tmp_path)
    group = groups.create("g")
    assert group.generation == 0

    written_1 = edges.replace_group_edges(
        group.id,
        [
            (
                EDGE_TYPE_SHARED_DEPENDENCY,
                "/repos/a",
                "com.example:shared@1.0",
                "/repos/b",
                "com.example:shared@1.0",
                1.0,
                {},
            )
        ],
    )
    assert {e.generation for e in written_1} == {1}
    assert groups.get(group.id).generation == 1

    written_2 = edges.replace_group_edges(
        group.id,
        [
            (
                EDGE_TYPE_SHARED_DEPENDENCY,
                "/repos/a",
                "com.example:shared@2.0",
                "/repos/b",
                "com.example:shared@2.0",
                1.0,
                {},
            )
        ],
    )
    assert {e.generation for e in written_2} == {2}
    assert groups.get(group.id).generation == 2

    # Still one live snapshot (ADR-0025 Option B, unchanged): the prior
    # generation's rows are gone, not retained as history.
    current = edges.list_for_group(group.id)
    assert {e.generation for e in current} == {2}
    assert [e.src_ref for e in current] == ["com.example:shared@2.0"]
    db.close()


def test_replace_group_edges_empty_edges_still_bumps_generation(
    tmp_path: Path,
) -> None:
    """A correlate run that finds zero edges still publishes a generation
    (proves the group side of the atomic transaction always commits, not
    only when there are edge rows to insert)."""
    db, groups, edges = _db(tmp_path)
    group = groups.create("g")
    edges.replace_group_edges(group.id, [])
    assert groups.get(group.id).generation == 1
    assert edges.list_for_group(group.id) == []
    db.close()


def test_correlate_group_stamps_generation_and_blast_radius_read_path(
    tmp_path: Path,
) -> None:
    """End-to-end: correlate_group publishes generation 1, then 2 on rerun;
    list_for_group (the read path build_blast_radius uses) reflects only the
    current generation — the minimal correlate_group/blast_radius wiring
    check called for by the ADR-0032 Phase 8 schema pass."""
    db, groups, edges = _db(tmp_path)
    groups.create("campaign")
    dps = make_git_repo(tmp_path / "campaign-dps")
    binder = make_git_repo(tmp_path / "binder")

    shared_pom = """
    <project>
      <dependencies>
        <dependency>
          <groupId>com.google.guava</groupId>
          <artifactId>guava</artifactId>
          <version>32.0.1-jre</version>
        </dependency>
      </dependencies>
    </project>
    """
    (dps.path / "pom.xml").write_text(shared_pom, encoding="utf-8")
    (binder.path / "pom.xml").write_text(shared_pom, encoding="utf-8")
    groups.add_member("campaign", repo_key_for_path(dps.path))
    groups.add_member("campaign", repo_key_for_path(binder.path))

    summary_1 = correlate_group(groups, edges, "campaign", codegraph_client=False)
    assert summary_1["edge_count"]
    group_id = str(summary_1["group_id"])
    rows_1 = edges.list_for_group(group_id)
    assert rows_1
    assert {r.generation for r in rows_1} == {1}
    assert groups.get(group_id).generation == 1

    summary_2 = correlate_group(groups, edges, "campaign", codegraph_client=False)
    rows_2 = edges.list_for_group(group_id)
    assert {r.generation for r in rows_2} == {2}
    assert groups.get(group_id).generation == 2
    assert summary_2["edge_count"] == summary_1["edge_count"]
    db.close()
