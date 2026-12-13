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
        con.execute(f"UPDATE pages SET {k}=? WHERE url=?", (v, url))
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


NAMES = ("consensus-algorithms", "distributed-locks", "isolation-levels")


def test_a_moved_section_is_retired_or_queued(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        read = _ok(con, f"/fundamentals/{NAMES[0]}")
        dup = f"{B}/fundamentals/{NAMES[1]}"
        store.mark(con, dup, "duplicate", "2026-12-10")
        link = f"{B}/fundamentals/{NAMES[2]}"
        con.execute("INSERT INTO inventory(url, source) VALUES (?, 'link')", (link,))
        old = [_failed(con, f"/distributed-systems/{n}") for n in NAMES]
        store.enqueue(con, old[0], 1, 1.0, "retry")
        got = moved.settle(con, DAY)
        assert got == [
            {"url": old[0], "to": read, "read": "yes"},
            {"url": old[1], "to": dup, "read": "yes"},
            {"url": old[2], "to": link, "read": "queued"},
        ]
        assert [_status(con, u) for u in old] == ["gone"] * 3
        assert _queued(con) == {link}  # read twins are not queued again
        assert store.get_meta(con, moved.META) == {
            old[0]: read, old[1]: dup, old[2]: link,
        }  # fmt: skip
        assert moved.settle(con, DAY) == []  # settled once


def test_lone_name_matches_and_living_sections_are_not_moves(tmp_path: Path) -> None:
    """educative.io 2026-12-13: two courses with a lesson of the same name."""
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        _ok(con, "/courses/openai-fde/single-agent-workflow")
        lone = _failed(con, "/courses/anthropic-fde/single-agent-workflow")
        for n in NAMES:  # a section that still has a readable page
            _ok(con, f"/new/{n}")
            _failed(con, f"/old/{n}")
        _ok(con, "/old/still-readable-page")
        scattered = [_failed(con, f"/gone-sec/{n}") for n in NAMES]
        for i, n in enumerate(NAMES):  # twins in three different sections
            _ok(con, f"/s{i}/{n}")
        assert moved.settle(con, DAY) == []
        assert _status(con, lone) == "network"
        assert {_status(con, u) for u in scattered} == {"network"}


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
        for n in NAMES:
            _ok(con, f"/domain-knowledge/{n}")
        old = [_failed(con, f"/distributed-systems/{n}") for n in NAMES]
    state: dict[str, Any] = {}
    doctor.daily(paths, state, dt.date(2026, 12, 14), lambda _m: None)
    assert state["moved"] == {H: 3}
    doctor.report(paths, state)
    text = (doctor.folder(paths) / "latest.md").read_text(encoding="utf-8")
    assert f"settled today: 3 ({H} 3)" in text
    with store.connect(paths, H, create=False) as con:
        assert {_status(con, u) for u in old} == {"gone"}
    doctor.daily(paths, state, dt.date(2026, 12, 14), lambda _m: None)
    assert state["moved"] == {H: 3}  # same day: nothing new to add
