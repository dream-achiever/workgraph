# SPDX-License-Identifier: Apache-2.0
"""Study learning sites without a sitemap (feed + index links), the refetch
rule for undated pages, the per-run cap and the built-in catalog.
No network: every fetch is a fake."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import sites, sites_catalog, sites_discover

TODAY = dt.date(2026, 11, 24)
BODY = "Consistent hashing maps keys and nodes onto one ring of hash values. " * 20
HOME = b"""<html><body><nav><a href="/tags/db/">db</a></nav>
<a href=/posts/hashing.html>Hashing</a> <a href="posts/raft.html#intro">Raft</a>
<a href="/page/2/">older</a> <a href="/cover.png">img</a>
<a href="https://elsewhere.com/x">x</a> <a href="/">home</a></body></html>"""
FEED = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Raft</title><link>http://blog.ex/posts/raft.html</link>
<pubDate>Mon, 02 Nov 2026 10:00:00 GMT</pubDate></item></channel></rss>"""


def page(title: str) -> bytes:
    return (
        f"<html><title>{title}</title><article><p>{BODY}</p></article></html>".encode()
    )


class Web:
    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages, self.calls = pages, []  # type: ignore[var-annotated]

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url not in self.pages:
            raise OSError(f"404 {url}")
        return self.pages[url]


def blog() -> Web:
    return Web(
        {
            "https://blog.ex/": HOME,
            "https://blog.ex/feed.xml": FEED,
            "https://blog.ex/posts/hashing.html": page("Consistent hashing"),
            "https://blog.ex/posts/raft.html": page("Raft"),
        }
    )


def test_discover_reads_index_links_and_dates_them_from_the_feed() -> None:
    site = {"url": "https://blog.ex/", "paths": []}
    found = sites_discover.discover(site, blog())
    # tags, pagination, images, other hosts and home itself are dropped;
    # the feed's http:// link lands on the site's https:// URL with its date
    assert found == {
        "https://blog.ex/posts/hashing.html": "",
        "https://blog.ex/posts/raft.html": "2026-11-02",
    }


def test_a_path_index_that_is_missing_falls_back_to_home() -> None:
    site = {"url": "https://blog.ex/", "paths": ["/posts"]}
    found = sites_discover.discover(site, blog())  # /posts itself is a 404
    assert set(found) == {
        "https://blog.ex/posts/hashing.html",
        "https://blog.ex/posts/raft.html",
    }


def test_a_one_page_site_is_its_own_article() -> None:
    web = Web({"https://one.ex/": page("How complex systems fail")})
    assert sites_discover.discover({"url": "https://one.ex/", "paths": []}, web) == {
        "https://one.ex/": ""
    }


def test_sync_without_sitemap_saves_articles(tmp_path: Path) -> None:
    paths, web = HubPaths(tmp_path), blog()
    site = sites.add(paths, "blog.ex", [], "expert")
    counts = sites.sync_site(paths, site, web, pause=0, today=TODAY)
    assert counts["kept"] == 2
    assert {p["title"] for p in sites.pages(paths)} == {"Consistent hashing", "Raft"}
    assert sites.matching(paths, "consistent hashing")[0][1]["title"] == (
        "Consistent hashing"
    )


def test_a_thin_sitemap_is_topped_up_from_the_links(tmp_path: Path) -> None:
    web = blog()
    web.pages["https://blog.ex/sitemap.xml"] = b"""<?xml version="1.0"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://blog.ex/posts/raft.html</loc><lastmod>2026-11-03</lastmod></url>
</urlset>"""
    paths = HubPaths(tmp_path)
    site = sites.add(paths, "blog.ex", [], "expert")
    assert sites.sync_site(paths, site, web, pause=0, today=TODAY)["kept"] == 2
    raft = next(p for p in sites.pages(paths) if p["title"] == "Raft")
    assert raft["lastmod"] == "2026-11-03"  # the sitemap's date wins


def test_undated_pages_wait_refetch_days(tmp_path: Path) -> None:
    paths, web = HubPaths(tmp_path), blog()
    site = sites.add(paths, "blog.ex", [], "expert")
    sites.sync_site(paths, site, web, pause=0, today=TODAY)
    later = TODAY + dt.timedelta(days=sites.REFETCH_DAYS - 1)
    web.calls.clear()
    counts = sites.sync_site(paths, site, web, pause=0, today=later)
    assert counts["fetched"] == 0 and counts["unchanged"] == 2
    much_later = TODAY + dt.timedelta(days=sites.REFETCH_DAYS)
    counts = sites.sync_site(paths, site, web, pause=0, today=much_later)
    assert counts["fetched"] == 1  # the undated one; the dated one is unchanged


def test_due_is_oldest_first_and_a_run_is_capped(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    for host in ("a.ex", "b.ex", "c.ex"):
        sites.add(paths, host, [], "expert")
    sites._stamp(paths, "https://a.ex/", TODAY - dt.timedelta(days=9))
    sites._stamp(paths, "https://b.ex/", TODAY - dt.timedelta(days=30))
    order = [sites.host_of(s["url"]) for s in sites.due(paths, TODAY)]
    assert order == ["c.ex", "b.ex", "a.ex"]  # never synced, then oldest
    web = Web({})
    out = sites.sync(paths, web, only_due=True, max_pages=1, max_sites=2)
    assert len(out) <= 2 and not any("a.ex" in u for u in web.calls)


# -------------------------------------------------------------------- catalog
def test_builtin_catalog_is_well_formed() -> None:
    rows = sites_catalog.load()
    assert len(rows) >= 100
    hosts = [sites.host_of(r["url"]) for r in rows]
    assert len(hosts) == len(set(hosts)), "a site is listed twice"
    for r in rows:
        assert r["url"].startswith("https://") and r["url"].endswith("/")
        assert r["topics"] and r["why"], r["url"]
        assert all(p.startswith("/") for p in r["paths"]), r["url"]
    topics = sites_catalog.topics(rows)
    for field in ("distributed-systems", "databases", "scale", "llm", "java"):
        assert topics.get(field, 0) >= 5, field


def test_catalog_pick_and_add_keep_your_own_sites(tmp_path: Path) -> None:
    rows = sites_catalog.load()
    with pytest.raises(ValueError, match="unknown topic"):
        sites_catalog.pick(rows, ["astrology"])
    java = sites_catalog.pick(rows, ["java"])
    assert java and all("java" in r["topics"] for r in java)
    assert len(sites_catalog.pick(rows, ["all"])) == len(rows)
    paths = HubPaths(tmp_path)
    mine = sites.add(paths, "https://shipilev.net/", ["/jvm/"], "official")
    added, kept = sites_catalog.add(paths, java)
    assert (added, kept) == (len(java) - 1, 1)
    shipilev = next(s for s in sites.load(paths) if "shipilev" in s["url"])
    assert shipilev == mine  # your paths and tier stay
    assert sites_catalog.add(paths, java) == (0, len(java))


def test_unreadable_catalog_is_empty(tmp_path: Path) -> None:
    bad = tmp_path / "c.toml"
    bad.write_text("[[site]\nurl=", encoding="utf-8")
    assert sites_catalog.load(bad) == []


def test_link_scan_is_linear_on_a_hostile_page() -> None:
    import time

    hostile = ("<a " + "x" * 50 + " ") * 40_000  # many unclosed <a, no href
    web = Web({"https://bad.ex/": hostile.encode()})
    start = time.monotonic()
    assert sites_discover.links({"url": "https://bad.ex/", "paths": []}, web) == {}
    assert time.monotonic() - start < 2


def test_catalog_has_no_duplicate_hosts_and_covers_lld_and_global_scale() -> None:
    rows = sites_catalog.load()
    hosts = [sites.host_of(r["url"]) for r in rows]
    assert len(hosts) == len(set(hosts))
    topics = sites_catalog.topics(rows)
    for t in (
        "lld",
        "distributed-systems",
        "scale",
        "streaming",
        "networking",
        "agents",
    ):
        assert topics.get(t, 0) >= 2, t


def test_every_catalog_field_has_sites_to_read() -> None:
    """Each ``[[field]]`` a concept can fall into has enough catalog sites
    that one quiet or unreachable blog does not leave the concept with none."""
    rows = sites_catalog.load()
    assert len(rows) >= 300
    topics = sites_catalog.topics(rows)
    for field in sites_catalog.fields():
        assert topics.get(field, 0) >= 8, field
