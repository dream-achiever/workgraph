# SPDX-License-Identifier: Apache-2.0
"""Site-index steps that ended in a kill or a false alarm in the week to
2026-12-27: the page counts read every page's text, the STAR scan and the site
list did not stop when the run's time was up, and a site with nothing to sign
in to was tried again and again."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import crawl, practice, run, signin, star, store
from workgraph.agents.study.siteindex import list as sl
from workgraph.agents.study.siteindex import signin_job as sjob

DAY = dt.date(2026, 12, 27)


def _ok_page(paths: HubPaths, host: str) -> None:
    with store.connect(paths, host) as con:
        con.execute(
            "INSERT INTO pages(url, title, kind, headings, text, status, fetched) "
            "VALUES (?, 'A page', 'post', ?, ?, 'ok', '2026-12-26')",
            (f"https://{host}/a", json.dumps(["A page"]), "word " * 2000),
        )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT status, COUNT(*), MIN(fetched), MAX(fetched) FROM pages WHERE "
        "status IN ('blocked','short') AND fetched >= '2026-12-14' GROUP BY status",
        "SELECT COUNT(*) FROM pages WHERE status='ok'",
    ],
)
def test_status_counts_never_read_the_page_text(tmp_path: Path, sql: str) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "a.example") as con:
        con.execute("DROP INDEX IF EXISTS pages_status")  # an older index file
    with store.connect(paths, "a.example") as con:
        plan = " ".join(str(r[3]) for r in con.execute("EXPLAIN QUERY PLAN " + sql))
    assert "COVERING INDEX pages_status" in plan


def test_star_scan_stops_and_the_rest_waits(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    for h in ("a.example", "b.example", "c.example"):
        _ok_page(paths, h)
    left = iter([False, True, True])
    seen: dict[str, str] = {}
    star.incidents(
        paths, since={"b.example": "2026-12-01"}, seen=seen, stop=lambda: next(left)
    )
    # a: scanned; b: keeps its old day; c: never scanned, so read in full later
    assert seen == {"a.example": "2026-12-26", "b.example": "2026-12-01"}
    assert star.cards(paths, day=DAY, stop=lambda: True) == 0
    star.cards(paths, day=DAY)
    assert set(practice.progress(paths)["star_seen"]) == {
        "a.example", "b.example", "c.example",
    }  # fmt: skip


def test_site_list_keeps_the_old_file_when_time_is_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    site = {"host": "a.example", "url": "https://a.example/", "bookmarks": 1}
    monkeypatch.setattr(crawl, "candidates", lambda p, alive=True: [dict(site)])
    p = sl.refresh(paths)
    assert p is not None
    old = p.read_text(encoding="utf-8")
    assert sl.refresh(paths, stop=lambda: True) is None
    assert p.read_text(encoding="utf-8") == old


def test_time_is_up_only_for_a_scheduled_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "_left", lambda: None)  # typed by hand
    assert not run._time_up()
    monkeypatch.setattr(run, "_left", lambda: run.STOP_MARGIN + 5.0)
    assert not run._time_up()
    monkeypatch.setattr(run, "_left", lambda: run.STOP_MARGIN - 5.0)
    assert run._time_up()


@pytest.mark.parametrize(
    ("walls", "fails", "account", "tried"),
    [
        (1, 5, "", False),  # contextual.ai: one forwarded page, 5 failed tries
        (1, 1, "", True),  # one failure may be a slow page: try again
        (3, 5, "", True),  # enough pages behind the wall: the back-off decides
        (1, 5, "other", True),  # signed in with another account: a real reason
    ],
)
def test_a_site_with_nothing_to_sign_in_to_is_dropped_after_two_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    walls: int,
    fails: int,
    account: str,
    tried: bool,
) -> None:
    paths = HubPaths(tmp_path)
    host = "vendor.example"
    row: dict[str, Any] = {"host": host, "walls": walls, "account": account}
    monkeypatch.setattr(signin, "todo", lambda *a, **k: [row])
    sjob._save(paths, {host: {"auto": "2026-12-20", "fails": fails}})  # type: ignore[dict-item]
    got = sjob.with_todo(paths, [{"host": host, "url": f"https://{host}/"}], [])
    assert got == ([host] if tried else [])
    # a site that waits for you is never dropped here
    assert sjob.with_todo(paths, [], [host]) == [host]
