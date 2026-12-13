# SPDX-License-Identifier: Apache-2.0
"""Pages that moved without a redirect (``siteindex_moved``, ADR-0077 §39)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_doctor as doctor
from workgraph.agents.study import siteindex_moved as moved
from workgraph.agents.study import siteindex_store as store

H = "school.example.com"
B = f"https://{H}"
DAY = "2026-12-14"


def _ok(con: Any, path: str) -> str:
    url = f"{B}{path}"
    store.save_page(
        con,
        {"url": url, "title": path, "text": "x " * 400, "status": "ok",
         "fetched": "2026-12-01", "kind": "post"},
    )  # fmt: skip
    return url


def _failed(con: Any, path: str, status: str = "network", **kw: Any) -> str:
    url = f"{B}{path}"
    store.mark(con, url, status, "2026-12-10")
    for k, v in kw.items():
        con.execute(f"UPDATE pages SET {k}=? WHERE url=?", (v, url))  # noqa: S608
    return url


def _status(con: Any, url: str) -> str:
    row = con.execute("SELECT status FROM pages WHERE url=?", (url,)).fetchone()
    return str(row[0]) if row else ""


def _queued(con: Any) -> set[str]:
    return {r[0] for r in con.execute("SELECT url FROM queue")}


def test_slug_needs_an_article_name_below_a_section() -> None:
    assert moved.slug(f"{B}/distributed-systems/consensus-algorithms") == (
        "consensus-algorithms"
    )
    assert moved.slug(f"{B}/a/deadlocks/") == "deadlocks"
    assert moved.slug(f"{B}/consensus-algorithms") == ""  # top level
    assert moved.slug(f"{B}/java/intro") == ""  # too short
    assert moved.slug(f"{B}/java/introduction") == ""  # generic


def test_failed_page_with_a_read_twin_is_retired(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        new = _ok(con, "/domain-knowledge/consensus-algorithms")
        old = _failed(con, "/distributed-systems/consensus-algorithms")
        store.enqueue(con, old, 1, 1.0, "retry")
        got = moved.settle(con, DAY)
        assert got == [{"url": old, "to": new, "read": "yes"}]
        assert _status(con, old) == "gone"
        assert _status(con, new) == "ok"
        assert old not in _queued(con)
        assert new not in _queued(con)  # already read: nothing to queue
        assert store.get_meta(con, moved.META) == {old: new}
        assert moved.settle(con, DAY) == []  # settled once


def test_failed_page_with_a_known_link_queues_it(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        _ok(con, "/home-page/start-here-now")
        old = _failed(con, "/concurrency-and-transactions/distributed-locks")
        new = f"{B}/fundamentals/distributed-locks"
        con.execute("INSERT INTO inventory(url, source) VALUES (?, 'link')", (new,))
        got = moved.settle(con, DAY)
        assert got == [{"url": old, "to": new, "read": "queued"}]
        assert new in _queued(con)
        assert _status(con, old) == "gone"


def test_no_twin_blocks_bookmarks_and_common_names_stay(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        lone = _failed(con, "/systems/rate-limiter-design")
        blocked = _failed(con, "/old/race-conditions", "blocked")
        _ok(con, "/new/race-conditions")
        bkm = _failed(con, "/old/semaphores-explained", bookmarked=1)
        _ok(con, "/new/semaphores-explained")
        common = _failed(con, "/java/hello-world-program")
        for lang in ("python", "go", "rust"):
            _ok(con, f"/{lang}/hello-world-program")
        assert moved.settle(con, DAY) == []
        assert _status(con, lone) == "network"
        assert _status(con, blocked) == "blocked"
        assert _status(con, bkm) == "network"
        assert _status(con, common) == "network"


def test_two_failed_copies_are_not_twins_of_each_other(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        a = _failed(con, "/a/consistency-models")
        b = _failed(con, "/b/consistency-models", "gone")
        assert moved.settle(con, DAY) == []
        assert (_status(con, a), _status(con, b)) == ("network", "gone")


def test_doctor_settles_moves_daily_and_reports_them(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        _ok(con, "/domain-knowledge/consensus-algorithms")
        old = _failed(con, "/distributed-systems/consensus-algorithms")
    state: dict[str, Any] = {}
    doctor.daily(paths, state, dt.date(2026, 12, 14), lambda m: None)
    assert state["moved"] == {H: 1}
    doctor.report(paths, state)
    text = (doctor.folder(paths) / "latest.md").read_text(encoding="utf-8")
    assert f"settled today: 1 ({H} 1)" in text
    with store.connect(paths, H, create=False) as con:
        assert _status(con, old) == "gone"
    doctor.daily(paths, state, dt.date(2026, 12, 14), lambda m: None)
    assert state["moved"] == {H: 1}  # same day: nothing new to add
