# SPDX-License-Identifier: Apache-2.0
"""A site the run had no time for is read by the next run, not skipped for
the day (study-sites.log 2026-12-09: thita.ai re-scored 1,976 URLs in the
run's last seconds, read 0 pages, and counted as done today)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_run
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 9)


def _site(host: str) -> dict[str, Any]:
    url = f"https://{host}/a"
    return {
        "host": host,
        "url": f"https://{host}/",
        "seeds": [url],
        "whole": False,
        "bookmarks": 1,
    }


def test_a_site_out_of_time_with_nothing_read_is_not_done_today(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    day = DAY.isoformat()
    with store.connect(paths, "a.dev") as con:
        store.set_meta(
            con, "last_run", {"day": day, "read": 0, "stopped": crawl.OUT_OF_TIME}
        )
    assert not siteindex_run._ran_today(paths, "a.dev", day)
    with store.connect(paths, "a.dev") as con:  # some pages read: its slice is done
        store.set_meta(
            con, "last_run", {"day": day, "read": 3, "stopped": crawl.OUT_OF_TIME}
        )
    assert siteindex_run._ran_today(paths, "a.dev", day)


def test_a_site_whose_every_page_failed_does_not_lead_every_run(
    tmp_path: Path,
) -> None:
    """glassdoor.com 2026-12-15: a bot check on each page, read 0, failed 3,
    out of time: it led 4 runs in a row and used up each one's time."""
    paths = HubPaths(tmp_path)
    day = DAY.isoformat()
    for tried in ({"failed": 3}, {"walls": 1}, {"archived": 1}):
        with store.connect(paths, "g.dev") as con:
            store.set_meta(
                con,
                "last_run",
                {"day": day, "read": 0, "stopped": crawl.OUT_OF_TIME, **tried},
            )
        assert siteindex_run._ran_today(paths, "g.dev", day), tried


def test_crawl_says_out_of_time_when_the_clock_ran_out(tmp_path: Path) -> None:
    lines: list[str] = []
    got = crawl.crawl(
        HubPaths(tmp_path),
        _site("a.dev"),
        max_pages=5,
        minutes=0,
        get=lambda u: b"",
        log=lines.append,
        pause=0,
        today=DAY,
    )
    assert got["read"] == 0 and got["stopped"] == crawl.OUT_OF_TIME
    assert any(crawl.OUT_OF_TIME in line for line in lines)


def test_run_starts_no_new_site_in_its_last_minute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: None)
    monkeypatch.setattr(siteindex_run, "time", clock)
    sites = [_site("a.dev"), _site("b.dev")]
    monkeypatch.setattr(siteindex_run.crawl, "candidates", lambda p, **k: sites)
    crawled: list[str] = []

    def fake(p: HubPaths, s: dict[str, Any], **k: Any) -> dict[str, Any]:
        crawled.append(s["host"])
        now[0] += 6 * 60 - 30  # the first site used all but 30 s of the run
        return {}

    monkeypatch.setattr(siteindex_run.crawl, "crawl", fake)
    lines: list[str] = []
    siteindex_run.run(
        HubPaths(tmp_path),
        minutes=6,
        today=DAY,
        get=lambda u: b"",
        signin_first=False,
        log=lines.append,
    )
    assert crawled == ["a.dev"]
    assert any("the next run goes on" in line for line in lines)
