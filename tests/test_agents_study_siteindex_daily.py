# SPDX-License-Identifier: Apache-2.0
"""Daily sites (interview experiences posted every day) go first and their
start pages are read again each day."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_planner as planner
from workgraph.agents.study import siteindex_sources as sources
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 1)
H = "ambitionbox.com"
START = "https://www.ambitionbox.com/interviews"


def test_set_daily_approves_an_unknown_host_and_undoes(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    assert sources.set_daily(paths, "www.AmbitionBox.com") == [H]
    assert sources.daily(paths) == {H}
    assert sources.load(paths)["discovered"][H]["status"] == "approved"
    assert sources.set_daily(paths, H, False) == []


def test_candidates_mark_daily_sites(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    sources.set_daily(paths, H)
    rows = {s["host"]: s for s in crawl.candidates(paths, alive=False)}
    assert rows[H]["daily"] is True


def test_planner_puts_daily_sites_first_with_or_without_gaps(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    sites = [{"host": "a.com"}, {"host": "b.com"}, {"host": H, "daily": True}]
    assert planner.order(paths, list(sites), {})[0]["host"] == H
    got = planner.order(paths, [dict(s) for s in sites], {"offer/dsa": 1.0})
    assert got[0]["host"] == H


def _site(paths: HubPaths) -> dict[str, Any]:
    return {
        "host": H,
        "url": "https://www.ambitionbox.com/",
        "seeds": [START],
        "whole": False,
        "daily": True,
        "bookmarks": 0,
    }


def test_daily_start_page_is_read_again_the_next_day_not_the_same_day(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    calls: list[str] = []

    def web(url: str, private: dict[str, str] | None = None) -> bytes:
        calls.append(url)
        return (
            b"<html><head><title>Interviews</title></head><body>"
            + (b"<p>Amazon SDE 2 interview experience, system design round.</p>" * 20)
            + b"</body></html>"
        )

    for day in (DAY, DAY, DAY + dt.timedelta(days=1)):
        crawl.crawl(paths, _site(paths), max_pages=5, get=web, pause=0, today=day)
    assert calls.count(START) == 2  # day 1, again on day 2, not twice on day 1
    with store.connect(paths, H, create=False) as con:
        assert store.page(con, START)["fetched"][:10] == "2026-12-02"
