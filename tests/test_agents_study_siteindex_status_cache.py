# SPDX-License-Identifier: Apache-2.0
"""``study site status`` counts a site again only when its index changed."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import daily, query, store

HOST = "a.example.org"
DAY = dt.date(2027, 1, 2)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setattr(query.clock, "today", lambda: DAY)
    p = HubPaths(tmp_path)
    with store.connect(p, HOST) as con:
        _page(con, "a", "2027-01-01", "retry")
        _page(con, "b", "2026-12-20", "retry")
    return p


def _page(con: sqlite3.Connection, name: str, day: str, via: str = "") -> None:
    con.execute(
        "INSERT INTO pages (url, status, fetched, via) VALUES (?, 'ok', ?, ?)",
        (f"https://{HOST}/{name}", f"{day}T10:00:00", via),
    )


def _count(monkeypatch: pytest.MonkeyPatch, mod: Any, name: str) -> list[int]:
    calls: list[int] = []
    real = getattr(mod, name)
    monkeypatch.setattr(mod, name, lambda *a: calls.append(1) or real(*a))
    return calls


def test_unchanged_site_is_not_read_again_a_changed_one_is(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, days = (_count(monkeypatch, query, "_counted"),
                  _count(monkeypatch, daily, "_count_days"))  # fmt: skip
    first = query.status(paths)
    assert query.status(paths) == first and len(rows) == 1
    got = daily._pages(paths, "2026-12-27", "")
    assert daily._pages(paths, "2026-12-27", "") == got and len(days) == 1
    assert set(got) == {"2027-01-01"}  # an older day is kept, not shown
    with store.connect(paths, HOST) as con:
        _page(con, "c", "2027-01-02")
    assert query.status(paths)[0]["ok"] == 3 and len(rows) == 2
    assert daily._pages(paths, "2026-12-27", "")["2027-01-02"].read == 1


def test_healed_follows_the_day_without_a_new_count(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _count(monkeypatch, query, "_counted")
    assert query.status(paths)[0]["healed"] == 1
    monkeypatch.setattr(query.clock, "today", lambda: DAY + dt.timedelta(days=30))
    assert query.status(paths)[0]["healed"] == 0 and len(calls) == 1


def test_status_writes_nothing_to_an_index(paths: HubPaths) -> None:
    before = store.db_path(paths, HOST).stat().st_mtime_ns
    query.status(paths)
    assert store.db_path(paths, HOST).stat().st_mtime_ns == before


def test_an_index_from_before_a_column_is_brought_up_to_date(paths: HubPaths) -> None:
    con = sqlite3.connect(store.db_path(paths, HOST))
    con.execute("ALTER TABLE pages DROP COLUMN xcanon")
    con.commit()
    con.close()
    assert query.status(paths)[0]["ok"] == 2
