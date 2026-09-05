# SPDX-License-Identifier: Apache-2.0
"""ADR-0033 Phase A: `tool_call_log` store (Investigation 041)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from workgraph.__main__ import main
from workgraph.db import Database, JobStore, Migrator, utcnow_iso
from workgraph.stats import ToolCallLogStore


def _store(tmp_path: Path) -> tuple[Database, ToolCallLogStore]:
    db = Database(tmp_path / "workgraph.sqlite3")
    Migrator(db).migrate()
    return db, ToolCallLogStore(db)


def test_record_writes_a_row_with_expected_fields(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    store.record(
        tool="workgraph_blast_radius",
        group_name="campaign",
        duration_ms=12.5,
        ok=True,
        response_bytes=1024,
        cross_repo_hit=True,
        retention_days=90,
    )
    rows = db.fetchall("SELECT * FROM tool_call_log")
    assert len(rows) == 1
    row = rows[0]
    assert row["tool"] == "workgraph_blast_radius"
    assert row["group_name"] == "campaign"
    assert row["duration_ms"] == 12.5
    assert row["ok"] == 1
    assert row["response_bytes"] == 1024
    assert row["cross_repo_hit"] == 1
    db.close()


def test_cross_repo_hit_none_persists_as_null(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    store.record(
        tool="workgraph_search",
        group_name=None,
        duration_ms=1.0,
        ok=True,
        response_bytes=10,
        cross_repo_hit=None,
        retention_days=90,
    )
    row = db.fetchall("SELECT * FROM tool_call_log")[0]
    assert row["cross_repo_hit"] is None
    assert row["group_name"] is None
    db.close()


def test_cross_repo_hit_false_persists_as_zero_not_null(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    store.record(
        tool="workgraph_coupled_repos",
        group_name="campaign",
        duration_ms=1.0,
        ok=True,
        response_bytes=10,
        cross_repo_hit=False,
        retention_days=90,
    )
    row = db.fetchall("SELECT * FROM tool_call_log")[0]
    assert row["cross_repo_hit"] == 0
    db.close()


def test_ok_false_persists_for_error_path(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    store.record(
        tool="workgraph_blast_radius",
        group_name=None,
        duration_ms=1.0,
        ok=False,
        response_bytes=10,
        cross_repo_hit=None,
        retention_days=90,
    )
    row = db.fetchall("SELECT * FROM tool_call_log")[0]
    assert row["ok"] == 0
    db.close()


def test_purge_clears_the_table_and_returns_count(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    for _ in range(3):
        store.record(
            tool="workgraph_search",
            group_name=None,
            duration_ms=1.0,
            ok=True,
            response_bytes=1,
            cross_repo_hit=None,
            retention_days=90,
        )
    assert len(db.fetchall("SELECT * FROM tool_call_log")) == 3
    deleted = store.purge()
    assert deleted == 3
    assert db.fetchall("SELECT * FROM tool_call_log") == []
    db.close()


def test_prune_older_than_removes_only_rows_past_cutoff(tmp_path: Path) -> None:
    db, store = _store(tmp_path)
    old_ts = (
        (datetime.now(UTC) - timedelta(days=100)).replace(microsecond=0).isoformat()
    )
    recent_ts = utcnow_iso()
    db.execute(
        """
        INSERT INTO tool_call_log (
            id, tool, called_at, group_name, duration_ms, ok,
            response_bytes, cross_repo_hit
        ) VALUES ('old', 'workgraph_search', ?, NULL, 1.0, 1, 1, NULL)
        """,
        (old_ts,),
    )
    db.execute(
        """
        INSERT INTO tool_call_log (
            id, tool, called_at, group_name, duration_ms, ok,
            response_bytes, cross_repo_hit
        ) VALUES ('recent', 'workgraph_search', ?, NULL, 1.0, 1, 1, NULL)
        """,
        (recent_ts,),
    )
    cutoff = (datetime.now(UTC) - timedelta(days=90)).replace(microsecond=0).isoformat()
    deleted = store.prune_older_than(cutoff)
    assert deleted == 1
    remaining = db.fetchall("SELECT id FROM tool_call_log")
    assert [str(r["id"]) for r in remaining] == ["recent"]
    db.close()


def test_cli_stats_purge_resolved_jobs_deletes_superseded_rows(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    config = tmp_path / "c.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data_dir}"\n', encoding="utf-8"
    )
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    old = jobs.enqueue("sync", coalesce_key="k", max_attempts=1)
    claimed = jobs.claim_next()
    assert claimed is not None
    jobs.mark_failed(claimed.id, "boom")
    latest = jobs.enqueue_debounced(
        "sync", coalesce_key="k", not_before="2026-01-01T00:00:00", max_attempts=1
    )
    claimed2 = jobs.claim_next(now="2026-01-01T00:00:00")
    assert claimed2 is not None
    jobs.mark_succeeded(claimed2.id)
    db.close()

    assert main(["stats", "--config", str(config), "--purge-resolved-jobs"]) == 0

    db2 = Database(data_dir / "workgraph.sqlite3")
    remaining = {str(r["id"]) for r in db2.fetchall("SELECT id FROM jobs")}
    assert old.id not in remaining
    assert latest.id in remaining
    db2.close()


def test_cli_stats_no_flags_errors(tmp_path: Path) -> None:
    config = tmp_path / "c.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")
    assert main(["stats", "--config", str(config)]) == 2
