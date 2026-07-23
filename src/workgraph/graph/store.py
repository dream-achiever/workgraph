# SPDX-License-Identifier: Apache-2.0
"""SQLite persistence for ``cross_repo_edges``."""

from __future__ import annotations

import json
from uuid import uuid4

from workgraph.db import Database, utcnow_iso
from workgraph.graph.models import CrossRepoEdge


class CrossRepoEdgeStore:
    """CRUD / replace for Phase 2+ cross-repo edges."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def replace_group_edges(
        self,
        group_id: str,
        edges: list[tuple[str, str, str, str, str, float, dict[str, object]]],
    ) -> list[CrossRepoEdge]:
        """Atomically replace all edges for ``group_id`` with ``edges``.

        Each tuple is ``(edge_type, src_repo_key, src_ref, dst_repo_key,
        dst_ref, confidence, evidence)``. Still one live snapshot per group
        (ADR-0025 Option B — no retained history), but the generation bump,
        delete, and inserts happen inside one transaction (ADR-0032 Surface
        A) so a concurrent reader never observes a mix of the old and new
        snapshot.
        """
        now = utcnow_iso()
        out: list[CrossRepoEdge] = []
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT generation FROM repo_groups WHERE id = ?", (group_id,)
            ).fetchone()
            generation = int(row["generation"]) + 1 if row is not None else 1
            conn.execute(
                "UPDATE repo_groups SET generation = ?, updated_at = ? WHERE id = ?",
                (generation, now, group_id),
            )
            conn.execute(
                "DELETE FROM cross_repo_edges WHERE group_id = ?", (group_id,)
            )
            for (
                edge_type,
                src_key,
                src_ref,
                dst_key,
                dst_ref,
                confidence,
                evidence,
            ) in edges:
                edge_id = str(uuid4())
                evidence_s = json.dumps(
                    evidence, separators=(",", ":"), sort_keys=True
                )
                conn.execute(
                    """
                    INSERT INTO cross_repo_edges (
                        id, group_id, edge_type, src_repo_key, src_ref,
                        dst_repo_key, dst_ref, confidence, evidence,
                        computed_at, generation
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        edge_id,
                        group_id,
                        edge_type,
                        src_key,
                        src_ref,
                        dst_key,
                        dst_ref,
                        float(confidence),
                        evidence_s,
                        now,
                        generation,
                    ),
                )
                out.append(
                    CrossRepoEdge(
                        id=edge_id,
                        group_id=group_id,
                        edge_type=edge_type,
                        src_repo_key=src_key,
                        src_ref=src_ref,
                        dst_repo_key=dst_key,
                        dst_ref=dst_ref,
                        confidence=float(confidence),
                        evidence=evidence_s,
                        computed_at=now,
                        generation=generation,
                    )
                )
        return out

    def list_for_group(
        self, group_id: str, *, edge_type: str | None = None
    ) -> list[CrossRepoEdge]:
        if edge_type is None:
            rows = self._db.fetchall(
                """
                SELECT * FROM cross_repo_edges
                WHERE group_id = ?
                ORDER BY edge_type, src_repo_key, dst_repo_key, src_ref, dst_ref
                """,
                (group_id,),
            )
        else:
            rows = self._db.fetchall(
                """
                SELECT * FROM cross_repo_edges
                WHERE group_id = ? AND edge_type = ?
                ORDER BY src_repo_key, dst_repo_key, src_ref, dst_ref
                """,
                (group_id, edge_type),
            )
        return [_row_to_edge(r) for r in rows]

    def count_for_group(self, group_id: str) -> int:
        rows = self._db.fetchall(
            "SELECT COUNT(*) AS n FROM cross_repo_edges WHERE group_id = ?",
            (group_id,),
        )
        return int(rows[0]["n"])

    def latest_computed_at(self, group_id: str) -> str | None:
        rows = self._db.fetchall(
            """
            SELECT computed_at FROM cross_repo_edges
            WHERE group_id = ?
            ORDER BY computed_at DESC
            LIMIT 1
            """,
            (group_id,),
        )
        if not rows:
            return None
        return str(rows[0]["computed_at"])


def _row_to_edge(row: object) -> CrossRepoEdge:
    return CrossRepoEdge(
        id=str(row["id"]),  # type: ignore[index]
        group_id=str(row["group_id"]),  # type: ignore[index]
        edge_type=str(row["edge_type"]),  # type: ignore[index]
        src_repo_key=str(row["src_repo_key"]),  # type: ignore[index]
        src_ref=str(row["src_ref"]),  # type: ignore[index]
        dst_repo_key=str(row["dst_repo_key"]),  # type: ignore[index]
        dst_ref=str(row["dst_ref"]),  # type: ignore[index]
        confidence=float(row["confidence"]),  # type: ignore[index]
        evidence=str(row["evidence"]),  # type: ignore[index]
        computed_at=str(row["computed_at"]),  # type: ignore[index]
        generation=int(row["generation"]),  # type: ignore[index]
    )
