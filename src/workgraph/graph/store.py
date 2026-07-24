# SPDX-License-Identifier: Apache-2.0
"""SQLite persistence for ``cross_repo_edges`` and ``datasources``/
``datasource_references``.
"""

from __future__ import annotations

import json
from uuid import uuid4

from workgraph.db import Database, utcnow_iso
from workgraph.graph.models import (
    CrossRepoEdge,
    Datasource,
    DatasourceHit,
    DatasourceReference,
)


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


class DatasourceStore:
    """CRUD for ``datasources`` / ``datasource_references`` (ADR-0032 Surface B).

    Not generation-pinned like ``cross_repo_edges`` — these tables gained no
    ``generation`` column (ADR-0032 Surface A pinning is scoped to
    ``cross_repo_edges`` reads only). Callers that need read-isolation across
    both stores in one MCP call still get it "for free" by doing these reads
    inside the same ``Database.read_transaction()`` block already wrapping
    the ``cross_repo_edges`` reads (see ``mcp/server.py``).
    """

    def __init__(self, database: Database) -> None:
        self._db = database

    def replace_repo_references(
        self, repo_key: str, hits: list[DatasourceHit]
    ) -> list[DatasourceReference]:
        """Atomically replace ``repo_key``'s own ``datasource_references``.

        Get-or-create the ``datasources`` row per distinct ``identity_key``
        (unique across *all* repos — this is the row that unifies two repos'
        evidence into one hop), then delete+insert only this repo's own
        reference rows, so re-scanning one repo never touches another's.
        """
        now = utcnow_iso()
        out: list[DatasourceReference] = []
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM datasource_references WHERE repo_key = ?", (repo_key,)
            )
            for hit in hits:
                row = conn.execute(
                    "SELECT id FROM datasources WHERE identity_key = ?",
                    (hit.identity_key,),
                ).fetchone()
                if row is None:
                    ds_id = str(uuid4())
                    conn.execute(
                        """
                        INSERT INTO datasources
                            (id, kind, name, identity_key, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (ds_id, hit.kind, hit.name, hit.identity_key, now),
                    )
                else:
                    ds_id = str(row["id"])
                ref_id = str(uuid4())
                symbol_ref = f"{hit.file_path}:{hit.line}"
                evidence = json.dumps(
                    {
                        "file": hit.file_path,
                        "line": hit.line,
                        "line_text": hit.raw_line,
                    },
                    separators=(",", ":"),
                    sort_keys=True,
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO datasource_references (
                        id, datasource_id, repo_key, symbol_ref, evidence, computed_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (ref_id, ds_id, repo_key, symbol_ref, evidence, now),
                )
                out.append(
                    DatasourceReference(
                        id=ref_id,
                        datasource_id=ds_id,
                        repo_key=repo_key,
                        symbol_ref=symbol_ref,
                        evidence=evidence,
                        computed_at=now,
                    )
                )
        return out

    def datasource_ids_for_repo(self, repo_key: str) -> list[str]:
        rows = self._db.fetchall(
            """
            SELECT DISTINCT datasource_id FROM datasource_references
            WHERE repo_key = ?
            """,
            (repo_key,),
        )
        return [str(r["datasource_id"]) for r in rows]

    def get_datasource(self, datasource_id: str) -> Datasource:
        rows = self._db.fetchall(
            "SELECT * FROM datasources WHERE id = ?", (datasource_id,)
        )
        if not rows:
            raise KeyError(datasource_id)
        return _row_to_datasource(rows[0])

    def references_for_datasource(
        self, datasource_id: str
    ) -> list[DatasourceReference]:
        rows = self._db.fetchall(
            """
            SELECT * FROM datasource_references
            WHERE datasource_id = ?
            ORDER BY repo_key, symbol_ref
            """,
            (datasource_id,),
        )
        return [_row_to_reference(r) for r in rows]


def _row_to_datasource(row: object) -> Datasource:
    return Datasource(
        id=str(row["id"]),  # type: ignore[index]
        kind=str(row["kind"]),  # type: ignore[index]
        name=str(row["name"]),  # type: ignore[index]
        identity_key=str(row["identity_key"]),  # type: ignore[index]
        created_at=str(row["created_at"]),  # type: ignore[index]
    )


def _row_to_reference(row: object) -> DatasourceReference:
    return DatasourceReference(
        id=str(row["id"]),  # type: ignore[index]
        datasource_id=str(row["datasource_id"]),  # type: ignore[index]
        repo_key=str(row["repo_key"]),  # type: ignore[index]
        symbol_ref=str(row["symbol_ref"]),  # type: ignore[index]
        evidence=str(row["evidence"]),  # type: ignore[index]
        computed_at=str(row["computed_at"]),  # type: ignore[index]
    )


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
