# SPDX-License-Identifier: Apache-2.0
"""An offline minute must not empty a site in the website index for good:
DNS failure is "network" (retried), a run stops on a network streak, and an
empty seeded site is seeded again with back-off (siteindex_outage)."""

from __future__ import annotations

import datetime as dt
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex import DAY, SITE, B, FakeWeb, _http, _site
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_outage as outage
from workgraph.agents.study import siteindex_store as store

HOST = "learn.example.org"


def _dns(url: str) -> urllib.error.URLError:
    return urllib.error.URLError(
        OSError(8, "nodename nor servname provided, or not known")
    )


class Offline:
    """Every request fails like a Mac without network (DNS lookup fails)."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
        self.calls += 1
        raise _dns(url)


def _statuses(paths: HubPaths) -> dict[str, str]:
    with store.connect(paths, HOST, create=False) as con:
        return {r[0]: r[1] for r in con.execute("SELECT url, status FROM pages")}


def _queued(paths: HubPaths) -> int:
    with store.connect(paths, HOST, create=False) as con:
        return int(con.execute("SELECT COUNT(*) FROM queue").fetchone()[0])


def test_dns_failure_is_network_not_gone() -> None:
    assert crawl._status(_dns("https://x.example/")) == "network"
    assert crawl._status(ValueError("cannot resolve x.example")) == "network"
    # a real 404 still means the page is gone
    assert crawl._status(_http("https://x.example/a", 404)) == "gone"


def test_offline_run_stops_early_and_keeps_pages_queued(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = _site(paths)
    web = Offline()
    got = crawl.crawl(paths, site, max_pages=50, get=web, pause=0, today=DAY)
    assert got["stopped"] == outage.STOPPED
    assert got["read"] == 0
    assert "gone" not in _statuses(paths).values()
    assert _queued(paths) > 0  # the pages wait for the next run
    # back online the same day: the queued pages are read
    again = crawl.crawl(
        paths, site, max_pages=50, get=FakeWeb(SITE), pause=0, today=DAY
    )
    assert again["read"] >= 9
    assert _statuses(paths)[f"{B}/"] == "ok"


def test_one_network_blip_does_not_stop_the_run(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = _site(paths)
    blip: dict[str, Any] = dict(SITE)
    blip[f"{B}/blog/"] = _dns(f"{B}/blog/")
    got = crawl.crawl(paths, site, max_pages=50, get=FakeWeb(blip), pause=0, today=DAY)
    assert got["stopped"] != outage.STOPPED
    assert got["read"] >= 8


def _strand(paths: HubPaths, site: dict[str, Any]) -> None:
    """The state the old rule left: seeded, every page 'gone', empty queue."""
    with store.connect(paths, HOST) as con:
        store.set_meta(con, "seeded", DAY.isoformat())
        for u in (f"{B}/", f"{B}/cheatsheet/", f"{B}/old-page"):
            store.mark(con, u, "gone", DAY.isoformat())


def test_empty_site_is_seeded_again_next_day(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = _site(paths)
    _strand(paths, site)
    same_day = crawl.crawl(
        paths, site, max_pages=50, get=FakeWeb(SITE), pause=0, today=DAY
    )
    assert same_day["read"] == 0  # waits a day first
    nxt = DAY + dt.timedelta(days=1)
    got = crawl.crawl(paths, site, max_pages=50, get=FakeWeb(SITE), pause=0, today=nxt)
    assert got["read"] >= 9
    assert _statuses(paths)[f"{B}/"] == "ok"


def test_reseed_backs_off_and_stops_once_a_page_is_read(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = _site(paths)
    _strand(paths, site)
    tries = []
    with store.connect(paths, HOST) as con:
        for d in range(1, 12):
            day = DAY + dt.timedelta(days=d)
            if outage.reseed(con, site, day):
                tries.append(d)
                con.execute("DELETE FROM queue")  # the run failed again
        assert tries == [1, 3, 7]  # waits 1, 2, 4 days
        con.execute("UPDATE pages SET status='ok' WHERE url=?", (f"{B}/",))
        assert outage.reseed(con, site, DAY + dt.timedelta(days=60)) == 0


def test_reseed_leaves_a_site_with_queued_or_unseeded_pages_alone(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    site = _site(paths)
    later = DAY + dt.timedelta(days=5)
    with store.connect(paths, HOST) as con:
        assert outage.reseed(con, site, later) == 0  # never seeded
        store.set_meta(con, "seeded", DAY.isoformat())
        store.mark(con, f"{B}/", "gone", DAY.isoformat())
        store.enqueue(con, f"{B}/blog/", 1, 1.0, "link")
        assert outage.reseed(con, site, later) == 0  # still has work queued
        con.execute("DELETE FROM queue")
        store.mark(con, f"{B}/private/x", "robots", DAY.isoformat())
        assert outage.reseed(con, site, later) == 1  # robots stays out


def test_settled_probe_asks_again_before_saying_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Mac that just woke: DNS fails for seconds, then works (study tick
    2026-12-09 15:37:36 "offline", 15:38:55 online in the same run)."""
    answers = iter([False, False, True])
    slept: list[float] = []
    now = [0.0]

    def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    monkeypatch.setattr(outage, "internet_up", lambda *a, **k: next(answers))
    assert outage.internet_up_settled(sleep=sleep, clock=lambda: now[0])
    assert slept == [outage.WAIT_EVERY_S]


def test_settled_probe_still_says_offline_when_it_stays_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]

    def sleep(s: float) -> None:
        now[0] += s

    monkeypatch.setattr(outage, "internet_up", lambda *a, **k: False)
    assert not outage.internet_up_settled(sleep=sleep, clock=lambda: now[0])
    assert now[0] >= outage.SETTLE_S


def test_one_sites_errors_do_not_claim_the_network_is_down() -> None:
    """Real log 2026-12-10 16:49: "site tutflix.com: read 0, ... (network down:
    pages put back ...)" then "site tutflix.com: unreachable" - the per-site
    line now states what it knows; the run's next line gives the verdict."""
    assert "network down" not in outage.STOPPED and "offline" not in outage.STOPPED
