# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: one real caller per migrated area goes through ``workgraph.state``
and still writes exactly what it wrote before."""

from __future__ import annotations

import json
import sqlite3
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph import daemon, state
from workgraph.agents import context, todo
from workgraph.agents.career import store as career_store
from workgraph.agents.context import HubPaths
from workgraph.agents.health import issues
from workgraph.agents.schedule import runner as schedule_runner
from workgraph.agents.study import config as study_config
from workgraph.agents.study import siteindex_store
from workgraph.db import Database


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Counts atomic writes (``_open_temp``) and locked appends (``_same_file``)."""
    seen = {"atomic": 0, "append": 0}
    real_temp, real_same = state._open_temp, state._same_file

    def temp(target: Path, perms: int) -> tuple[int, Path]:
        seen["atomic"] += 1
        return real_temp(target, perms)

    def same(fd: int, path: Path) -> bool:
        seen["append"] += 1
        return real_same(fd, path)

    monkeypatch.setattr(state, "_open_temp", temp)
    monkeypatch.setattr(state, "_same_file", same)
    return seen


def _no_temp_left(folder: Path) -> None:
    assert not [p for p in folder.rglob("*") if p.name.endswith(".tmp")]


# -- core ----------------------------------------------------------------------


def test_core_database_gets_wal_and_a_30s_busy_wait(tmp_path: Path) -> None:
    db = Database(tmp_path / "workgraph.db")
    con = db.connect()
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert con.execute("PRAGMA busy_timeout").fetchone()[0] == 30_000
    finally:
        con.close()


def test_core_launchctl_calls_are_timed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kw)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(daemon.subprocess, "run", fake)
    daemon._launchctl_enable(label="com.example.test")
    assert seen[0]["timeout"] == daemon.LAUNCHCTL_TIMEOUT_S == 30.0


def test_hub_runner_has_a_default_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(context, "DEFAULT_RUN_TIMEOUT_S", 0.2)
    with pytest.raises(subprocess.TimeoutExpired):
        context._default_runner(["sleep", "5"])
    done = context._default_runner(["sh", "-c", "echo ok"], timeout=10)
    assert done.stdout == "ok\n"  # a caller's own timeout still wins


# -- schedule ------------------------------------------------------------------


def test_schedule_step_log_is_one_locked_append_with_the_same_bytes(
    tmp_path: Path, spy: dict[str, int]
) -> None:
    log = tmp_path / "logs" / "job.log"
    schedule_runner.run_step(["sh", "-c", "printf no-newline"], 30, log)
    text = log.read_text()
    head, body = text.split("\n", 2)[1:]
    assert head.startswith("=== ") and head.endswith(" $ sh -c printf no-newline")
    assert body == "no-newline\n=== exit 0\n"
    assert spy["append"] == 1


# -- study ---------------------------------------------------------------------


def test_study_write_json_keeps_its_format_and_is_atomic(
    tmp_path: Path, spy: dict[str, int]
) -> None:
    p = tmp_path / "study" / "state.json"
    study_config.write_json(p, {"b": [1, 2], "a": "ü"})
    assert (
        p.read_text(encoding="utf-8")
        == '{\n  "b": [\n    1,\n    2\n  ],\n  "a": "\\u00fc"\n}\n'
    )
    assert spy["atomic"] == 1
    _no_temp_left(tmp_path)


def test_study_site_index_opens_in_wal_and_reads_while_writing(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with siteindex_store.connect(paths, "example.org") as con:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        con.commit()
        con.execute("BEGIN IMMEDIATE")  # the indexer mid-write
        ro = state.connect(siteindex_store.db_path(paths, "example.org"), readonly=True)
        try:
            ro.execute("SELECT count(*) FROM pages").fetchone()  # does not block
        finally:
            ro.close()
        con.rollback()


# -- career --------------------------------------------------------------------


def test_career_append_row_is_locked_and_private(
    tmp_path: Path, spy: dict[str, int]
) -> None:
    p = tmp_path / "career" / "rows.jsonl"
    career_store.append_row(p, {"x": "é"})
    career_store.append_row(p, {"x": 2})
    assert p.read_text(encoding="utf-8") == '{"x": "é"}\n{"x": 2}\n'
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert spy["append"] == 2


# -- health ----------------------------------------------------------------------


def test_health_issue_ledger_is_written_atomically(
    tmp_path: Path, spy: dict[str, int]
) -> None:
    paths = HubPaths(tmp_path)
    issues.save(paths, {})
    assert issues.ledger_file(paths).read_text() == '{\n "issues": []\n}'
    assert spy["atomic"] == 1
    _no_temp_left(tmp_path)


# -- the rest ------------------------------------------------------------------


def test_todo_queue_stays_private_and_atomic(
    tmp_path: Path, spy: dict[str, int]
) -> None:
    paths = HubPaths(tmp_path)
    iid, created = todo.add_item(paths, "Log in to the VPN", command="vpn up")
    assert created
    path = todo.queue_path(paths)
    assert iid in json.dumps(json.loads(path.read_text()))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert spy["atomic"] >= 1
    _no_temp_left(tmp_path)


def test_foreign_browser_db_is_read_immutable_and_never_changed(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import cookies

    db = tmp_path / "Cookies"
    con = sqlite3.connect(db)
    con.execute("create table meta (key text, value text)")
    con.execute("insert into meta values ('version', '24')")
    con.execute(
        "create table cookies (host_key text, name text, encrypted_value blob, "
        "value text, expires_utc int, last_access_utc int)"
    )
    con.commit()
    con.close()
    before = db.read_bytes()
    version, rows = cookies.rows(db, "example.org", 0)
    assert (version, rows) == (24, [])
    assert db.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Cookies"]
