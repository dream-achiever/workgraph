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

import threading
from pathlib import Path

from helpers_discovery import make_git_repo
from workgraph.db import Database, Migrator, utcnow_iso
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


def test_transaction_prevents_torn_read_across_connections(tmp_path: Path) -> None:
    """Concurrency proof for ADR-0032 Surface A, not just sequential coverage.

    Mirrors ``CrossRepoEdgeStore.replace_group_edges``'s exact statement
    sequence (SELECT generation -> UPDATE repo_groups -> DELETE old edges ->
    [pause before commit] -> INSERT new edges) inside ``Database.transaction()``
    on a writer connection, while a **separate** ``Database``/connection
    (simulating a concurrent MCP reader) polls ``list_for_group`` mid-window,
    before the writer's ``with`` block exits and commits.

    A pre-fix manual probe using ``self._db.execute()`` per statement (the
    pre-Phase-8 behavior) was confirmed to make the mid-window reader observe
    an empty edge list (old rows deleted and committed individually, new rows
    not yet written) — a real torn read. This test asserts that does NOT
    happen once the sequence is wrapped in one ``Database.transaction()``:
    the reader must see the fully-intact prior generation, never a mix.
    """
    db_writer = Database(tmp_path / "t.sqlite3")
    Migrator(db_writer).migrate()
    groups_writer = RepoGroupStore(db_writer)
    edges_writer = CrossRepoEdgeStore(db_writer)
    group = groups_writer.create("g")
    edges_writer.replace_group_edges(
        group.id,
        [(EDGE_TYPE_SHARED_DEPENDENCY, "/a", "v1", "/b", "v1", 1.0, {})],
    )
    assert groups_writer.get(group.id).generation == 1

    # A second Database instance = a second sqlite3 connection to the same
    # file, standing in for a concurrent MCP-call reader.
    db_reader = Database(tmp_path / "t.sqlite3")
    edges_reader = CrossRepoEdgeStore(db_reader)
    groups_reader = RepoGroupStore(db_reader)

    reached_pause = threading.Event()
    resume = threading.Event()

    def publish_generation_2() -> None:
        with db_writer.transaction() as conn:
            row = conn.execute(
                "SELECT generation FROM repo_groups WHERE id = ?", (group.id,)
            ).fetchone()
            generation = int(row["generation"]) + 1
            conn.execute(
                "UPDATE repo_groups SET generation = ?, updated_at = ? WHERE id = ?",
                (generation, utcnow_iso(), group.id),
            )
            conn.execute(
                "DELETE FROM cross_repo_edges WHERE group_id = ?", (group.id,)
            )
            reached_pause.set()
            assert resume.wait(timeout=10), "test deadlocked waiting for resume"
            conn.execute(
                """
                INSERT INTO cross_repo_edges (
                    id, group_id, edge_type, src_repo_key, src_ref,
                    dst_repo_key, dst_ref, confidence, evidence,
                    computed_at, generation
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "edge2",
                    group.id,
                    EDGE_TYPE_SHARED_DEPENDENCY,
                    "/a",
                    "v2",
                    "/b",
                    "v2",
                    1.0,
                    "{}",
                    utcnow_iso(),
                    generation,
                ),
            )
            # conn.commit() happens on with-block exit (Database.transaction)

    writer_thread = threading.Thread(target=publish_generation_2)
    writer_thread.start()
    assert reached_pause.wait(timeout=5), "writer never reached the pause point"

    # Mid-transaction: old rows deleted and repo_groups.generation updated on
    # the writer connection, but NOT committed yet.
    mid_rows = edges_reader.list_for_group(group.id)
    mid_generation = groups_reader.get(group.id).generation

    resume.set()
    writer_thread.join(timeout=10)
    assert not writer_thread.is_alive(), "writer thread did not finish"

    after_rows = edges_reader.list_for_group(group.id)
    after_generation = groups_reader.get(group.id).generation

    # The core claim: never torn. The reader saw either the complete prior
    # snapshot or the complete new one — never an in-between state (e.g. an
    # empty edge list with a bumped generation, which is what the pre-fix
    # per-statement-commit style produces).
    assert (mid_generation, [r.src_ref for r in mid_rows]) == (1, ["v1"])
    assert (after_generation, [r.src_ref for r in after_rows]) == (2, ["v2"])

    db_writer.close()
    db_reader.close()
