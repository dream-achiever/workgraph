# SPDX-License-Identifier: Apache-2.0
"""List a learning site's pages: its sitemap, robots.txt rules and which links are
wanted.

Split out of :mod:`workgraph.agents.study.sites` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import time
import urllib.parse
import urllib.robotparser
from collections.abc import Callable
from typing import Any

from workgraph import report
from workgraph.agents.hub.feeds import Fetch, _local, _text, safe_xml

Log = Callable[[str], None]


THIN_SITEMAP = 5  # fewer pages listed: also read the feed and index-page links


def host_of(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


# ------------------------------------------------------------------ sitemap
Robots = urllib.robotparser.RobotFileParser


def _robots(site: str, get: Fetch) -> tuple[Robots, list[str]]:
    rp = urllib.robotparser.RobotFileParser()
    maps: list[str] = []
    try:
        lines = (
            get(urllib.parse.urljoin(site, "/robots.txt"))
            .decode("utf-8", errors="replace")
            .splitlines()
        )
    except Exception:
        report.exception("study-sites", "_robots", expected=report.READ_ERRORS)
        lines = []
    rp.parse(lines)
    for line in lines:
        key, _, value = line.partition(":")
        if key.strip().lower() == "sitemap" and value.strip():
            # "Sitemap: /sitemap.xml" (dzone.com) is relative to the site
            maps.append(urllib.parse.urljoin(site, value.strip()))
    return rp, maps or [urllib.parse.urljoin(site, "/sitemap.xml")]


def sitemap_urls(
    data: bytes,
    get: Fetch,
    depth: int = 0,
    limit: int = 0,
    deadline: float = 0.0,
) -> dict[str, str]:
    """``url -> lastmod`` from a sitemap or a sitemap index (one level deep).

    An index can name hundreds of child sitemaps: with ``limit`` (URLs) or
    ``deadline`` (``time.monotonic()``) no further child is fetched once
    either is reached, so one big site cannot use up a whole run."""
    root = safe_xml(data)
    out: dict[str, str] = {}
    for el in root:
        if limit and len(out) >= limit:
            break
        kind = _local(el.tag)
        loc = lastmod = ""
        for c in el:
            name = _local(c.tag)
            if name == "loc":
                loc = _text(c)
            elif name == "lastmod":
                lastmod = _text(c)
        if not loc:
            continue
        if kind == "sitemap" and depth == 0:
            if deadline and time.monotonic() >= deadline:
                break
            try:
                out.update(sitemap_urls(get(loc), get, 1))
            except report.READ_ERRORS:  # a) a dead or broken sitemap
                continue
            except Exception:  # c) anything else: skip it, recorded
                report.exception("study-sites", "read a nested sitemap")
                continue
        elif kind == "url":
            out[loc] = lastmod
    return out


def wanted(url: str, site: dict[str, Any]) -> bool:
    if host_of(url) != host_of(site["url"]):
        return False
    path = urllib.parse.urlsplit(url).path or "/"
    under = site["paths"]
    # "/guides/" also takes the "/guides" index page itself
    return not under or any(path.startswith(p) or path == p.rstrip("/") for p in under)


def listing(
    site: dict[str, Any],
    get: Fetch,
    log: Log = lambda m: None,
    deadline: float = 0.0,
) -> tuple[Robots, dict[str, str], int]:
    """robots.txt, the site's wanted pages (``url -> lastmod``) from its
    sitemaps (or its feed and index links when the sitemap is thin), and how
    many sitemaps could not be read.

    ``deadline`` (a ``time.monotonic()`` value, 0 = none): no further sitemap
    is fetched after it. A sitemap index of hundreds of children read in full
    held the daily pack run silent for hours (2026-12-11, 2026-12-14)."""
    rp, maps = _robots(site["url"], get)
    urls: dict[str, str] = {}
    unreadable = 0
    limited = False
    for m in maps:
        if deadline and time.monotonic() >= deadline:
            log(f"sites: {host_of(site['url'])}: time limit reached in its sitemaps")
            break
        try:
            urls.update(sitemap_urls(get(m), get, deadline=deadline))
        except Exception as exc:
            report.exception("study-sites", "listing", exc, expected=report.READ_ERRORS)
            unreadable += 1
            log(f"sites: {host_of(site['url'])}: sitemap {m} unreadable ({exc})")
            if getattr(exc, "code", None) == 429:  # rate limited: ask no more
                limited = True  # (baeldung.com 2026-12-19: 3 x 429 in a run)
                break
    urls = {u: d for u, d in urls.items() if wanted(u, site)}
    late = bool(deadline) and time.monotonic() >= deadline
    if len(urls) < THIN_SITEMAP and not late and not limited:  # a stub: feed, index
        from workgraph.agents.study.learnsites import sites_discover

        found = sites_discover.discover(site, get)
        urls = {**{u: d for u, d in found.items() if wanted(u, site)}, **urls}
    for seed in site.get("seeds") or []:  # pages you bookmarked there
        if wanted(seed, site):
            urls.setdefault(seed, "")
    return rp, urls, unreadable
