# SPDX-License-Identifier: Apache-2.0
"""Study learning sites: config, sitemap reading, robots.txt, page text,
re-fetch only on change, concept matching and the reference corpus.
No network: every fetch is a fake."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import refs, sites

TODAY = dt.date(2026, 11, 24)
BODY = "Horizontal pod autoscaling scales replicas on CPU and custom metrics. " * 20

INDEX = b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://ex.com/sitemap-1.xml</loc></sitemap></sitemapindex>"""
MAP = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://ex.com/guides/k8s/autoscaling</loc><lastmod>2026-11-01</lastmod></url>
<url><loc>https://ex.com/guides/secret</loc><lastmod>2026-11-01</lastmod></url>
<url><loc>https://ex.com/guides/login-wall</loc><lastmod>2026-11-01</lastmod></url>
<url><loc>https://ex.com/pricing</loc><lastmod>2026-11-01</lastmod></url>
<url><loc>https://other.com/guides/x</loc><lastmod>2026-11-01</lastmod></url>
</urlset>"""
ROBOTS = b"User-agent: *\nDisallow: /guides/secret\nSitemap: https://ex.com/sitemap-index.xml\n"
PAGE = f"""<!doctype html><html><head><title>Kubernetes Autoscaling: HPA and VPA</title>
</head><body><nav>Menu Pricing Sign in</nav><main><h1>Autoscaling</h1><p>{BODY}</p>
</main><footer>(c) ex</footer></body></html>"""


class Web:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.pages = {
            "https://ex.com/robots.txt": ROBOTS,
            "https://ex.com/sitemap-index.xml": INDEX,
            "https://ex.com/sitemap-1.xml": MAP,
            "https://ex.com/guides/k8s/autoscaling": PAGE.encode(),
            "https://ex.com/guides/secret": PAGE.encode(),
            "https://ex.com/guides/login-wall": b"<html><main>Sign in</main></html>",
        }

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url not in self.pages:
            raise OSError(f"404 {url}")
        return self.pages[url]


def _paths(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path)
    sites.add(paths, "ex.com", ["guides/"], "expert")
    return paths


def test_add_normalises_and_replaces_by_host(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    assert sites.load(paths) == [
        {
            "url": "https://ex.com/",
            "paths": ["/guides/"],
            "tier": "expert",
            "kind": "sitemap",
        }
    ]
    sites.add(paths, "https://www.ex.com/x", [], "official")
    assert [s["tier"] for s in sites.load(paths)] == ["official"]
    assert sites.remove(paths, "ex.com") and sites.load(paths) == []
    assert sites.removed(paths) == {"ex.com"}
    assert not sites.remove(paths, "never-added.com")  # not on the list: not recorded
    assert sites.removed(paths) == {"ex.com"}
    with pytest.raises(ValueError):
        sites.add(paths, "ftp://ex.com", [], "expert")
    with pytest.raises(ValueError):
        sites.add(paths, "ex.com", [], "gossip")


def test_sync_reads_index_obeys_robots_and_drops_short_pages(tmp_path: Path) -> None:
    paths, web = _paths(tmp_path), Web()
    counts = sites.sync_site(paths, sites.load(paths)[0], web, pause=0, today=TODAY)
    # pricing (outside /guides/) and other.com are not listed
    assert counts == {"listed": 3, "fetched": 2, "kept": 1, "unchanged": 0,
                      "skipped": 2}  # fmt: skip
    assert "https://ex.com/guides/secret" not in web.calls  # robots.txt
    [page] = sites.pages(paths)
    assert page["title"] == "Kubernetes Autoscaling: HPA and VPA"
    assert "Menu Pricing" not in page["text"] and "(c) ex" not in page["text"]
    assert page["text"].startswith("# Autoscaling")


def test_unchanged_pages_are_not_fetched_again(tmp_path: Path) -> None:
    paths, web = _paths(tmp_path), Web()
    site = sites.load(paths)[0]
    sites.sync_site(paths, site, web, pause=0, today=TODAY)
    web.calls.clear()
    counts = sites.sync_site(paths, site, web, pause=0, today=TODAY)
    assert counts["unchanged"] == 1
    assert "https://ex.com/guides/k8s/autoscaling" not in web.calls


def test_max_pages_and_due(tmp_path: Path) -> None:
    paths, web = _paths(tmp_path), Web()
    assert [s["url"] for s in sites.due(paths, TODAY)] == ["https://ex.com/"]
    counts = sites.sync_site(paths, sites.load(paths)[0], web, max_pages=1, pause=0,
                             today=TODAY)  # fmt: skip
    assert counts["fetched"] == 1
    assert sites.due(paths, TODAY) == []
    assert sites.due(paths, TODAY + dt.timedelta(days=sites.AUTO_DAYS)) != []


def test_unreadable_site_does_not_raise(tmp_path: Path) -> None:
    paths = _paths(tmp_path)

    def down(url: str) -> bytes:
        raise OSError("offline")

    logs: list[str] = []
    counts = sites.sync_site(paths, sites.load(paths)[0], down, logs.append, pause=0)
    assert counts["listed"] == 0 and logs


def test_matching_needs_the_concept_words(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    sites.sync_site(paths, sites.load(paths)[0], Web(), pause=0, today=TODAY)
    [(score, page)] = sites.matching(paths, "Kubernetes autoscaling")
    assert score >= sites.MATCH_MIN and page["url"].endswith("/autoscaling")
    assert sites.matching(paths, "Design a parking lot") == []
    sites.remove(paths, "ex.com")  # a removed site's pages are not used
    assert sites.matching(paths, "Kubernetes autoscaling") == []


def test_matching_needs_the_rarest_word_and_reads_from_a_cache(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    site = sites.load(paths)[0]
    filler = "Notes on system design for interviews. " * 5
    for i in range(6):  # "design" and "lot" are common, "parking" is rare
        sites._save(paths, site, TODAY, f"https://ex.com/guides/p{i}",
                    f"A lot more to come {i}", "", filler)  # fmt: skip
    sites._save(paths, site, TODAY, "https://ex.com/guides/parking",
                "Parking lot system design", "", "Spots, tickets. " * 9)  # fmt: skip
    found = sites.matching(paths, "Design a parking lot")
    assert [p["url"] for _, p in found] == ["https://ex.com/guides/parking"]
    assert found[0][1]["text"].startswith("Spots")  # the full page comes back
    cache = sites.library_dir(paths) / sites.MATCH_CACHE
    assert cache.is_file()
    # a page changed since the cache was written is read again
    sites._save(paths, site, TODAY, "https://ex.com/guides/p0",
                "Parking lot design, part two", "x", filler)  # fmt: skip
    urls = {p["url"] for _, p in sites.matching(paths, "Design a parking lot")}
    assert urls == {"https://ex.com/guides/parking", "https://ex.com/guides/p0"}


def test_corpus_adds_site_pages_offline_and_cached_stays_empty(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    sites.sync_site(paths, sites.load(paths)[0], Web(), pause=0, today=TODAY)
    docs = refs.corpus(paths, "Kubernetes autoscaling", online=False)
    assert [(d.url, d.tier) for d in docs] == [
        ("https://ex.com/guides/k8s/autoscaling", "expert")
    ]
    # no cache yet: a re-check must still fetch the concept's references
    assert refs.cached(paths, "Kubernetes autoscaling") == []
    ps = refs.passages(docs, "How does the horizontal pod autoscaler decide?")
    assert ps and ps[0]["url"].endswith("/autoscaling")


def test_corpus_online_keeps_fetched_refs_and_adds_sites(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    sites.sync_site(paths, sites.load(paths)[0], Web(), pause=0, today=TODAY)

    def offline_web(url: str) -> bytes:
        raise OSError("no network in tests")

    docs = refs.corpus(paths, "Kubernetes autoscaling", get=offline_web, today=TODAY)
    assert docs[-1].url == "https://ex.com/guides/k8s/autoscaling"
    again = refs.cached(paths, "Kubernetes autoscaling")  # cache written now
    assert [d.url for d in again] == [d.url for d in docs]


def test_a_relative_sitemap_in_robots_txt_is_read_from_the_site() -> None:
    """dzone.com: "Sitemap: /sitemap.xml" was fetched as "/sitemap.xml" and
    failed with "not an http(s) URL" on every daily sync (2026-12-15)."""
    robots = (
        b"User-agent: *\nSitemap: /sitemap.xml\nSitemap: https://cdn.ex.com/b.xml\n"
    )
    _, maps = sites._robots("https://ex.com/", lambda u: robots)
    assert maps == ["https://ex.com/sitemap.xml", "https://cdn.ex.com/b.xml"]
