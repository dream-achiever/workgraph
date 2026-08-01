# SPDX-License-Identifier: Apache-2.0
"""Local-only tool-call logging (ADR-0033 Phase A, Investigation 041).

Append-only: one row per completed MCP tool call. No status column, no
transitions — unlike ``JobStore``, a call resolves synchronously within
the handler and is never retried by workgraph's own scheduler, so there is
no claim/retry/backoff/coalesce concept to model. Never logs full
query/pattern/symbol text or full response bodies (ADR-0033 non-goal).
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from workgraph.db import Database, utcnow_iso

# Opportunistic-prune probability per record() call. Retention pruning
# cannot depend on the daemon's own scheduler being alive — a `workgraph
# mcp` session (no daemon involved at all) would otherwise never prune.
# Pruning inline at the one write path every call already goes through
# needs no new scheduled task and works identically with or without a
# daemon running.
_PRUNE_PROBABILITY = 1 / 50


class ToolCallLogStore:
    """SQLite-backed store for ``tool_call_log`` (migration 10)."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def record(
        self,
        *,
        tool: str,
        group_name: str | None,
        duration_ms: float,
        ok: bool,
        response_bytes: int,
        cross_repo_hit: bool | None,
        retention_days: int,
    ) -> None:
        """Insert one call record; opportunistically prunes rows past retention."""
        self._db.execute(
            """
            INSERT INTO tool_call_log (
                id, tool, called_at, group_name, duration_ms, ok,
                response_bytes, cross_repo_hit
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid4()),
                tool,
                utcnow_iso(),
                group_name,
                float(duration_ms),
                1 if ok else 0,
                int(response_bytes),
                None if cross_repo_hit is None else (1 if cross_repo_hit else 0),
            ),
        )
        if random.random() < _PRUNE_PROBABILITY:
            cutoff = (
                (datetime.now(UTC) - timedelta(days=retention_days))
                .replace(microsecond=0)
                .isoformat()
            )
            self.prune_older_than(cutoff)

    def purge(self) -> int:
        """Delete all logged rows; return the number deleted."""
        cur = self._db.execute("DELETE FROM tool_call_log")
        return cur.rowcount

    def prune_older_than(self, cutoff_iso: str) -> int:
        """Delete rows with ``called_at`` before ``cutoff_iso``; return the count."""
        cur = self._db.execute(
            "DELETE FROM tool_call_log WHERE called_at < ?", (cutoff_iso,)
        )
        return cur.rowcount
