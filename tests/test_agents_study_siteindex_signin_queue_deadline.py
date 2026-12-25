# SPDX-License-Identifier: Apache-2.0
"""The sign-in queue scan stops before the job's time limit.

study-sites 2026-12-25 16:08 was killed at 900 s inside ``remind`` ->
``signin_queue.queue`` -> ``worth``: it opened every site index read-write,
each with a 30 s wait for a busy writer, and never looked at the clock.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import run as siteindex_run
from workgraph.agents.study.siteindex import signin_queue as squeue
from workgraph.agents.study.siteindex import store

DAY = dt.date(2026, 12, 25)


def _public(paths: HubPaths, host: str, goal: int = 3) -> None:
    """A public site with ``goal`` goal pages behind a sign-in wall."""
    with store.connect(paths, host) as con:
        for i in range(goal):
            url = f"https://{host}/w{i}"
            con.execute("INSERT INTO pages(url, status) VALUES (?, 'signin')", (url,))
            con.execute("INSERT INTO inventory(url, est) VALUES (?, 0.8)", (url,))
        store.set_meta(con, "signin", {"state": "public", "day": "2026-12-24"})


def test_no_deadline_is_the_old_queue(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _public(paths, "a.dev")
    rows, complete = squeue.queue_until(paths, None)
    assert complete and rows == squeue.queue(paths) and rows[0]["host"] == "a.dev"


def test_a_passed_deadline_stops_the_scan(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _public(paths, "a.dev")
    rows, complete = squeue.queue_until(paths, deadline=0.0, clock=lambda: 1.0)
    assert rows == [] and not complete


def test_a_busy_index_waits_seconds_not_half_a_minute(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _public(paths, "a.dev")
    _public(paths, "busy.dev")
    holder = sqlite3.connect(store.db_path(paths, "busy.dev"), timeout=1)
    holder.execute("PRAGMA locking_mode=EXCLUSIVE")  # blocks readers too (WAL)
    holder.execute("BEGIN EXCLUSIVE")  # another process writing it
    holder.execute("INSERT INTO meta(key, value) VALUES ('x', '1')")
    try:
        t = time.monotonic()
        rows, complete = squeue.queue_until(paths, time.monotonic() + 60)
        took = time.monotonic() - t
    finally:
        holder.rollback()
        holder.close()
    assert [r["host"] for r in rows] == ["a.dev"]  # busy.dev: next run
    assert complete  # a busy index is no reason to hold the reminder back
    assert took < 4 * squeue.BUSY_S + 1  # before: up to 30 s per open


def test_remind_out_of_time_sends_nothing_and_the_next_run_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    _public(paths, "a.dev")
    posted: list[Any] = []

    def post(items: list[Any]) -> int:
        posted.extend(items)
        return 1

    lines: list[str] = []
    # a scheduled run with less time left than the stop margin
    monkeypatch.setattr(siteindex_run, "_left", lambda: siteindex_run.STOP_MARGIN - 1)
    assert siteindex_run.remind(paths, DAY, post, lines.append) == 0
    assert posted == [] and not siteindex_run.reminder_path(paths).exists()
    assert "the next run sends it" in lines[-1]
    # the next run has time: the day's reminder goes out then
    monkeypatch.setattr(siteindex_run, "_left", lambda: 600.0)
    assert siteindex_run.remind(paths, DAY, post, lines.append) == 1
    assert len(posted) == 1


def test_bounded_scan_gives_the_same_rows_as_queue(tmp_path: Path) -> None:
    from workgraph.agents.study.siteindex import signin as si

    paths = HubPaths(tmp_path)
    _public(paths, "worth.dev", goal=4)
    _public(paths, "few.dev", goal=2)  # under UNLOCK_MIN
    _public(paths, "chosen.dev", goal=5)
    si.choose(paths, "chosen.dev", "public")  # your choice wins
    _public(paths, "needs.dev", goal=1)
    with store.connect(paths, "needs.dev") as con:
        store.set_meta(con, "signin", {"state": "needs", "expired": "2026-12-20"})
    _public(paths, "signed.dev", goal=6)
    with store.connect(paths, "signed.dev") as con:
        store.set_meta(con, "signin", {"state": "signed", "signed": True})
    rows, complete = squeue.queue_until(paths, time.monotonic() + 60)
    assert complete and rows == squeue.queue(paths)
    assert [r["host"] for r in rows] == ["worth.dev", "needs.dev"]
