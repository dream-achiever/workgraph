# SPDX-License-Identifier: Apache-2.0
"""Failed-job grouping, retry and clear (plan item E3)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from workgraph.__main__ import main
from workgraph.db import Database, JobStore, Migrator
from workgraph.doctor import inspect_data_dir
from workgraph.jobs.failures import (
    CAUSE_CORRUPT_INDEX,
    CAUSE_OTHER,
    CAUSE_PLUGIN_EXIT,
    CAUSE_TIMEOUT,
    CAUSE_TOOL_MISSING,
    classify_error,
    clear_failed,
    load_failure_groups,
    retry_failed,
    sample_error,
)

REPO_A = "/work/ws/repo-a"
REPO_B = "/work/ws/repo-b"


def _sync_error(error: str, stderr: str = "") -> str:
    return json.dumps(
        {
            "message": "repo.sync partial or complete failure",
            "plugins": [
                {"name": "graphify", "ok": True},
                {"name": "codegraph", "ok": False, "error": error, "stderr": stderr},
            ],
        }
    )


TIMEOUT = _sync_error("codegraph timed out after 600s (argv=[...])")
SCHEMA = _sync_error(
    "codegraph exited with 1", "✗ Failed to sync: no such table: unresolved_refs\n"
)


@pytest.mark.parametrize(
    ("error", "cause"),
    [
        (TIMEOUT, CAUSE_TIMEOUT),
        (SCHEMA, CAUSE_CORRUPT_INDEX),
        ("failed to execute codegraph: [Errno 2]", CAUSE_TOOL_MISSING),
        (_sync_error("codegraph exited with 2", "boom"), CAUSE_PLUGIN_EXIT),
        ("something else", CAUSE_OTHER),
        (None, CAUSE_OTHER),
    ],
)
def test_classify_error(error: str | None, cause: str) -> None:
    assert classify_error(error) == cause


def test_sample_error_prefers_the_failing_plugin_and_its_stderr() -> None:
    assert sample_error(SCHEMA) == (
        "codegraph: codegraph exited with 1: "
        "✗ Failed to sync: no such table: unresolved_refs"
    )
    assert sample_error("plain text\nsecond line") == "plain text"
    assert sample_error(None) == ""


@pytest.fixture
def db(tmp_path: Path) -> Any:
    database = Database(tmp_path / "workgraph.sqlite3")
    Migrator(database).migrate()
    yield database
    database.close()


def _fail(db: Database, path: str, error: str, key: str | None = None) -> str:
    """Drive one job to terminal FAILED (max_attempts=1)."""
    store = JobStore(db)
    job = store.enqueue(
        "repo.sync",
        payload=json.dumps({"path": path}),
        coalesce_key=key,
        max_attempts=1,
    )
    claimed = store.claim_next(now="9999-01-01T00:00:00+00:00")
    assert claimed is not None and claimed.id == job.id
    store.mark_failed(job.id, error)
    return job.id


def _status(db: Database) -> list[tuple[str, str]]:
    rows = db.fetchall("SELECT id, status FROM jobs ORDER BY rowid")
    return [(r["id"], r["status"]) for r in rows]


def test_groups_by_repo_kind_and_cause(db: Database) -> None:
    for _ in range(3):
        _fail(db, REPO_A, TIMEOUT, key=f"repo-sync:{REPO_A}")
    _fail(db, REPO_A, SCHEMA, key=f"repo-sync:{REPO_A}")
    _fail(db, REPO_B, TIMEOUT, key=f"repo-sync:{REPO_B}")

    groups = {(g.repo_path, g.cause): g.count for g in load_failure_groups(db)}
    assert groups == {
        (REPO_A, CAUSE_TIMEOUT): 3,
        (REPO_A, CAUSE_CORRUPT_INDEX): 1,
        (REPO_B, CAUSE_TIMEOUT): 1,
    }
    only_b = load_failure_groups(db, repo="repo-b")
    assert [(g.repo_path, g.count) for g in only_b] == [(REPO_B, 1)]


def test_doctor_health_groups_every_failed_row(db: Database, tmp_path: Path) -> None:
    for _ in range(25):  # more than the 20-row per-job detail cap
        _fail(db, REPO_A, TIMEOUT, key=f"repo-sync:{REPO_A}")
    health = inspect_data_dir(tmp_path)
    assert health.failed_job_count == 25
    assert len(health.failed_jobs) == 20
    assert [(g.repo_path, g.count) for g in health.failure_groups] == [(REPO_A, 25)]


def test_retry_requeues_newest_per_key_and_drops_older(db: Database) -> None:
    key = f"repo-sync:{REPO_A}"
    _fail(db, REPO_A, TIMEOUT, key=key)
    newest = _fail(db, REPO_A, TIMEOUT, key=key)
    other = _fail(db, REPO_B, TIMEOUT, key=f"repo-sync:{REPO_B}")

    now = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
    assert retry_failed(db, repo=REPO_A, now=now) == 1
    assert _status(db) == [(newest, "pending"), (other, "failed")]
    row = db.fetchall("SELECT attempts, not_before FROM jobs WHERE id = ?", (newest,))
    assert row[0]["attempts"] == 0
    assert row[0]["not_before"] == "2026-11-08T12:00:00+00:00"


def test_retry_skips_a_key_the_daemon_is_already_running(db: Database) -> None:
    key = f"repo-sync:{REPO_A}"
    failed = _fail(db, REPO_A, TIMEOUT, key=key)
    JobStore(db).enqueue(
        "repo.sync", payload=json.dumps({"path": REPO_A}), coalesce_key=key
    )
    assert retry_failed(db) == 0
    assert (failed, "failed") in _status(db)


def test_clear_dry_run_then_delete_and_forget_trend(db: Database) -> None:
    key = f"repo-sync:{REPO_A}"
    _fail(db, REPO_A, TIMEOUT, key=key)
    _fail(db, REPO_A, TIMEOUT, key=key)
    assert JobStore(db).get_failure_trend(key) is not None

    assert clear_failed(db, dry_run=True) == 2
    assert len(_status(db)) == 2
    assert clear_failed(db) == 2
    assert _status(db) == []
    assert JobStore(db).get_failure_trend(key) is None


def test_clear_older_than_keeps_recent_failures(db: Database) -> None:
    _fail(db, REPO_A, TIMEOUT, key="k")
    db.execute("UPDATE jobs SET updated_at = '2026-01-01T00:00:00+00:00'")
    recent = _fail(db, REPO_B, TIMEOUT, key="k2")
    now = datetime(2026, 11, 8, tzinfo=UTC)
    assert clear_failed(db, older_than_days=30, now=now) == 1
    assert [i for i, _ in _status(db)] == [recent]


def test_cli_jobs_list_retry_clear(
    db: Database,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _fail(db, REPO_A, SCHEMA, key=f"repo-sync:{REPO_A}")
    _fail(db, REPO_B, TIMEOUT, key=f"repo-sync:{REPO_B}")
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{tmp_path}"\n')

    assert main(["jobs", "list", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "corrupt_index" in out and REPO_A in out
    assert "no such table: unresolved_refs" in out

    assert main(["jobs", "retry", "--config", str(cfg), "--repo", "repo-a"]) == 0
    assert "re-queued 1 job(s)" in capsys.readouterr().out

    assert main(["jobs", "clear", "--config", str(cfg)]) == 0
    assert "would delete 1 failed job row(s)" in capsys.readouterr().out
    assert main(["jobs", "clear", "--config", str(cfg), "--yes"]) == 0
    assert "deleted 1 failed job row(s)" in capsys.readouterr().out
    assert main(["jobs", "list", "--config", str(cfg)]) == 0
    assert "no failed jobs" in capsys.readouterr().out
