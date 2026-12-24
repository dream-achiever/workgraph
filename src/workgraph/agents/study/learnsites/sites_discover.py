# SPDX-License-Identifier: Apache-2.0
"""Find a site's article pages when it publishes no sitemap.

Many of the best small sites (personal blogs, course pages, research notes)
have no ``sitemap.xml``. Two other public lists of their pages are nearly
always there: the RSS/Atom feed (the newest posts, with dates) and the links
on the home page or on the index pages you chose with ``--paths`` (often the
whole archive). Both are read here; the feed's date wins for a page in both.
Only same-site links under the chosen paths are kept, and listing, tag,
pagination and file links are dropped.
"""

from __future__ import annotations

import html
import re
import urllib.parse
from typing import Any

from workgraph import report
from workgraph.agents.study.feeds import Fetch, discover_feed, parse_feed

FEED_GUESSES = ("feed", "feed.xml", "rss.xml", "atom.xml", "index.xml", "rss")
MAX_LINKS = 400  # per site: enough for a whole blog archive
# one tag at a time ([^<>] cannot run past a tag): linear on hostile pages
_A = re.compile(r"<a\s[^<>]*?href\s*=\s*[\"']?([^\"'#<>\s]+)", re.I)
MAX_SCAN = 2_000_000  # characters of an index page scanned for links
_SKIP_PATH = re.compile(
    r"/(tags?|categor(y|ies)|page/\d+|authors?|search|login|signin|signup|"
    r"subscribe|archive/\d{4}/?$|feed|rss|wp-(admin|json|content))(/|$)",
    re.I,
)
_SKIP_EXT = re.compile(
    r"\.(xml|json|png|jpe?g|gif|svg|webp|ico|css|js|zip|gz|tar|mp[34]|mov|pdf)$", re.I
)


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


def _under(url: str, site: dict[str, Any]) -> bool:
    if _host(url) != _host(site["url"]):
        return False
    path = urllib.parse.urlsplit(url).path or "/"
    under = site.get("paths") or []
    return not under or any(path.startswith(p) for p in under)


def _clean(url: str, site: dict[str, Any] | None = None) -> str:
    """No query or fragment; on the site's own scheme (feeds often say http)."""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme
    if site and _host(url) == _host(site["url"]):
        scheme = urllib.parse.urlsplit(site["url"]).scheme
    return urllib.parse.urlunsplit((scheme, parts.netloc, parts.path, "", ""))


def index_pages(site: dict[str, Any]) -> list[str]:
    """The pages whose links list the articles: home and the chosen paths
    (a path's own index page may not exist; home usually links it all)."""
    root = site["url"]
    return list(
        dict.fromkeys(
            [root, *(urllib.parse.urljoin(root, p) for p in site.get("paths") or [])]
        )
    )


def article_link(url: str, site: dict[str, Any], indexes: set[str]) -> bool:
    if not url.startswith(("https://", "http://")) or not _under(url, site):
        return False
    path = urllib.parse.urlsplit(url).path
    if _SKIP_EXT.search(path) or _SKIP_PATH.search(path):
        return False
    return url.rstrip("/") not in indexes and path.strip("/") != ""


def links(
    site: dict[str, Any], get: Fetch, read: list[str] | None = None
) -> dict[str, str]:
    """Article links on the index pages (no dates: ``url -> ""``); the index
    pages that could be read are appended to ``read``."""
    pages = index_pages(site)
    indexes = {p.rstrip("/") for p in pages} | {site["url"].rstrip("/")}
    out: dict[str, str] = {}
    for page in pages:
        try:
            raw = get(page).decode("utf-8", errors="replace")
        except (OSError, ValueError):
            continue
        if read is not None:
            read.append(page)
        for href in _A.findall(raw[:MAX_SCAN]):
            url = _clean(urllib.parse.urljoin(page, html.unescape(href.strip())), site)
            if article_link(url, site, indexes):
                out.setdefault(url, "")
            if len(out) >= MAX_LINKS:
                return out
    return out


def feed(site: dict[str, Any], get: Fetch) -> dict[str, str]:
    """``url -> date`` from the feed the home page names, or a usual feed path."""
    root = site["url"]
    tries = [discover_feed(root, get)] + [
        urllib.parse.urljoin(base, name)
        for base in index_pages(site)
        for name in FEED_GUESSES
    ]
    for url in dict.fromkeys(t for t in tries if t):
        try:
            items = parse_feed(get(url), _host(root), "expert")
        except report.READ_ERRORS:  # a) not a feed: try the next
            continue
        except Exception:  # c) anything else: try the next, recorded
            report.exception("study-sites", "read a feed guess")
            continue
        found = {
            _clean(i.url, site): i.date.isoformat()
            for i in items
            if _under(i.url, site)
        }
        if found:
            return found
    return {}


def discover(site: dict[str, Any], get: Fetch) -> dict[str, str]:
    """Pages of a site without a sitemap: index links, dated by its feed; a
    site with neither (one long page) is its own article."""
    read: list[str] = []
    out = links(site, get, read)
    out.update(feed(site, get))
    return out or dict.fromkeys(read, "")
