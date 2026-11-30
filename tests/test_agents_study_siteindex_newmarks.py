# SPDX-License-Identifier: Apache-2.0
"""A bookmark added today is scanned and indexed today (§39.6)."""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import pytest

from test_agents_study_bookmarks import chrome
from workgraph.agents import HubPaths
from workgraph.agents.study import bookmarks, bookmarks_watch
from workgraph.agents.study import siteindex_newmarks as newmarks
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 11, 27)
OLD = "https://blog.old.dev/posts/consensus/"
NEW = "https://eng.new.dev/posts/raft-at-scale/"


def _bump(f: Path) -> None:
    t = f.stat().st_mtime + 60
    os.utime(f, (t, t))


def test_a_changed_bookmarks_file_asks_for_a_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, paths = tmp_path / "home", HubPaths(tmp_path / "hub")
    monkeypatch.setattr(bookmarks, "HOME", lambda: home)
    f = chrome(home, {"SD": [("Consensus", OLD)]})
    assert not bookmarks_watch.changed(paths)  # never scanned: the daily scan does it
    bookmarks.scan(paths, home, profiles=[], today=DAY)
    assert not bookmarks_watch.changed(paths)
    _bump(f)
    assert bookmarks_watch.changed(paths)
    bookmarks.scan(paths, home, profiles=[], today=DAY)
    assert not bookmarks_watch.changed(paths)


def test_firefox_history_file_is_not_watched(tmp_path: Path) -> None:
    places = tmp_path / "places.sqlite"
    places.write_text("x")
    marks = tmp_path / "Bookmarks"
    marks.write_text("{}")
    got = bookmarks_watch.stamp([("firefox", places), ("chrome", marks)])
    assert list(got) == [str(marks)]


def test_daily_scans_again_the_same_day_when_bookmarks_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import bookmarks_daily

    home, paths = tmp_path / "home", HubPaths(tmp_path / "hub")
    monkeypatch.setattr(bookmarks, "HOME", lambda: home)
    monkeypatch.setattr(bookmarks, "profiles_for", lambda p: [])
    f = chrome(home, {"SD": [("Consensus", OLD)]})
    bookmarks_daily.daily(paths, online=False, today=DAY)
    assert set(bookmarks.load(paths)["items"]) == {OLD}
    chrome(home, {"SD": [("Consensus", OLD), ("Raft", NEW)]})
    _bump(f)
    out = bookmarks_daily.daily(paths, online=False, today=DAY)
    assert "scan" in out and NEW in bookmarks.load(paths)["items"]


def _site(host: str, seeds: list[str]) -> dict[str, object]:
    return {"host": host, "url": f"https://{host}/", "seeds": seeds}


def test_sites_of_new_unread_bookmarks_go_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, paths = tmp_path / "home", HubPaths(tmp_path / "hub")
    chrome(home, {"SD": [("Consensus", OLD)]})
    bookmarks.scan(paths, home, profiles=[], today=DAY)  # the first scan: history
    later = DAY + dt.timedelta(days=2)
    chrome(home, {"SD": [("Consensus", OLD), ("Raft", NEW)]})
    bookmarks.scan(paths, home, profiles=[], today=later)
    assert newmarks.fresh_urls(paths, later) == {NEW}  # the first scan is not news

    chosen = [_site("blog.old.dev", [OLD]), _site("eng.new.dev", [NEW])]
    out = newmarks.first(paths, chosen, later)
    assert [s["host"] for s in out] == ["eng.new.dev", "blog.old.dev"]
    assert out[0]["fresh"] == 1 and "fresh" not in out[1]

    with store.connect(paths, "eng.new.dev") as con:  # read now: no longer first
        con.execute("INSERT INTO pages(url, status) VALUES (?, 'ok')", (NEW,))
    assert [s["host"] for s in newmarks.first(paths, chosen, later)] == [
        "blog.old.dev",
        "eng.new.dev",
    ]
    week_later = later + dt.timedelta(days=newmarks.FRESH_DAYS + 1)
    assert newmarks.fresh_urls(paths, week_later) == set()


def test_run_reads_a_new_bookmark_site_even_if_it_ran_today(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_run

    paths = HubPaths(tmp_path)
    today = dt.date(2026, 11, 30)
    site = _site("eng.new.dev", [NEW]) | {"whole": False, "bookmarks": 1}
    with store.connect(paths, "eng.new.dev") as con:
        store.set_meta(con, "last_run", {"day": today.isoformat()})
    monkeypatch.setattr(siteindex_run.crawl, "candidates", lambda p, **k: [site])
    monkeypatch.setattr(newmarks, "fresh_urls", lambda p, d: {NEW})
    crawled: list[str] = []
    monkeypatch.setattr(
        siteindex_run.crawl, "crawl", lambda p, s, **k: crawled.append(s["host"]) or {}
    )
    siteindex_run.run(
        paths, today=today, skip_done=True, get=lambda u: b"", signin_first=False
    )
    assert crawled == ["eng.new.dev"]
