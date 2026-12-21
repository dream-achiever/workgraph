# SPDX-License-Identifier: Apache-2.0
"""Big sitemap indexes stop at a URL limit or a deadline (the study-sites
job once hung for its whole 8-minute limit fetching hundreds of child maps)."""

from __future__ import annotations

import time
from typing import Any

from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_seed, sites

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def _index(n: int) -> bytes:
    maps = "".join(
        f"<sitemap><loc>https://big.example.org/map{i}.xml</loc></sitemap>"
        for i in range(n)
    )
    return f'<?xml version="1.0"?><sitemapindex {NS}>{maps}</sitemapindex>'.encode()


def _child(i: int, per: int = 10) -> bytes:
    urls = "".join(
        f"<url><loc>https://big.example.org/p{i}-{j}</loc></url>" for j in range(per)
    )
    return f'<?xml version="1.0"?><urlset {NS}>{urls}</urlset>'.encode()


class Counting:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        return _child(len(self.calls))


def test_without_limits_every_child_map_is_read() -> None:
    get = Counting()
    out = sites.sitemap_urls(_index(30), get)
    assert len(get.calls) == 30 and len(out) == 300  # the old behaviour stays


def test_limit_stops_fetching_child_maps() -> None:
    get = Counting()
    out = sites.sitemap_urls(_index(300), get, limit=25)
    assert len(get.calls) == 3  # 10 + 10 + 10 >= 25: no fourth fetch
    assert len(out) == 30


def test_deadline_stops_fetching_child_maps() -> None:
    get = Counting()
    out = sites.sitemap_urls(_index(300), get, deadline=time.monotonic() - 1)
    assert get.calls == [] and out == {}


class FakeCon:
    def __init__(self) -> None:
        self.queued: list[str] = []
        self.meta: dict[str, Any] = {}


def test_seed_passes_the_cap_and_deadline(monkeypatch: Any) -> None:
    con = FakeCon()
    monkeypatch.setattr(crawl.store, "enqueue", lambda c, u, *a: c.queued.append(u))
    monkeypatch.setattr(crawl.store, "set_meta", lambda c, k, v: c.meta.update({k: v}))
    monkeypatch.setattr(siteindex_seed, "SITEMAP_MAX", 15)
    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        return _index(300) if url.endswith("sitemap.xml") else _child(len(calls))

    site = {"host": "big.example.org", "url": "https://big.example.org/", "whole": True}
    robots = (None, ["https://big.example.org/sitemap.xml"])
    crawl.seed(con, site, get, robots, lambda m: None)
    assert len(calls) == 3  # index + 2 children reach the cap of 15
    assert len(con.meta["sitemap"]) == 15

    calls.clear()
    late = FakeCon()
    logs: list[str] = []
    crawl.seed(late, site, get, robots, logs.append, deadline=time.monotonic() - 1)
    assert calls == [] and any("cut short" in m for m in logs)


def _site_get(calls: list[str]) -> Any:
    def get(url: str) -> bytes:
        calls.append(url)
        if url.endswith("robots.txt"):
            return b"Sitemap: https://big.example.org/sitemap.xml\n"
        if url.endswith("sitemap.xml"):
            return _index(300)
        return _child(len(calls))

    return get


SITE = {"url": "https://big.example.org/", "paths": []}


def test_listing_without_deadline_reads_every_child_map() -> None:
    calls: list[str] = []
    _, urls, _ = sites.listing(SITE, _site_get(calls))
    assert len(calls) == 302 and len(urls) == 3000  # the old behaviour stays


def test_listing_deadline_stops_the_sitemaps() -> None:
    """The daily pack's site sync once sat silent for hours in one site's
    sitemap index (2026-12-11, 2026-12-14): past the deadline no sitemap is
    fetched, and the log says why."""
    calls: list[str] = []
    logs: list[str] = []
    late = time.monotonic() - 1
    sites.listing(SITE, _site_get(calls), logs.append, deadline=late)
    assert calls == ["https://big.example.org/robots.txt"]
    assert any("time limit reached in its sitemaps" in m for m in logs)


def test_sync_site_passes_its_deadline_to_the_listing(
    tmp_path: Any, monkeypatch: Any
) -> None:
    from workgraph.agents.context import HubPaths

    paths = HubPaths(home=tmp_path)
    seen: list[float] = []

    def fake_listing(site: Any, get: Any, log: Any, deadline: float = 0.0) -> Any:
        seen.append(deadline)
        return sites.urllib.robotparser.RobotFileParser(), {}, 0

    monkeypatch.setattr(sites, "listing", fake_listing)
    end = time.monotonic() + 60
    sites.sync_site(paths, dict(SITE), lambda u: b"", deadline=end, pause=0)
    fake = lambda: 0.0  # noqa: E731  a test clock: its deadline is not monotonic
    sites.sync_site(paths, dict(SITE), lambda u: b"", deadline=5, pause=0, clock=fake)
    assert seen == [end, 0.0]


class _Offers:
    """A frontier stand-in: every sitemap URL is offered (scored) to it."""

    def __init__(self) -> None:
        self.offered: list[str] = []

    def offer(self, con: Any, url: str, *a: Any) -> bool:
        self.offered.append(url)
        return True


def test_without_goal_limits_every_sitemap_and_url_is_seen(monkeypatch: Any) -> None:
    monkeypatch.setattr(crawl.store, "enqueue", lambda c, u, *a: c.queued.append(u))
    monkeypatch.setattr(crawl.store, "set_meta", lambda c, k, v: c.meta.update({k: v}))
    monkeypatch.setattr(siteindex_seed, "SITEMAP_MAX", 15)
    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        return _index(30) if "/index" in url else _child(len(calls))

    site = {"host": "big.example.org", "url": "https://big.example.org/", "whole": True}
    maps = [f"https://big.example.org/index{i}.xml" for i in range(4)]
    capped = _Offers()
    crawl.seed(
        FakeCon(),  # type: ignore[arg-type]
        site,
        get,
        (None, maps),
        lambda m: None,
        fr=capped,  # type: ignore[arg-type]
    )
    assert sum("/p" in u and "-" in u for u in capped.offered) == 15  # the old cap
    calls.clear()
    free = _Offers()
    con = FakeCon()
    crawl.seed(
        con,  # type: ignore[arg-type]
        site,
        get,
        (None, maps),
        lambda m: None,
        fr=free,  # type: ignore[arg-type]
        goal_unlimited=True,
    )
    assert sum("/index" in u for u in calls) == 4  # every sitemap, not 3
    assert (
        sum("/p" in u and "-" in u for u in free.offered) == 4 * 30 * 10
    )  # every URL scored
    assert len(con.meta["sitemap"]) == 1200
