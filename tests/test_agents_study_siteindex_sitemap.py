# SPDX-License-Identifier: Apache-2.0
"""Big sitemap indexes stop at a URL limit or a deadline (the study-sites
job once hung for its whole 8-minute limit fetching hundreds of child maps)."""

from __future__ import annotations

import time
from typing import Any

from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import sites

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
    monkeypatch.setattr(crawl, "SITEMAP_MAX", 15)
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
