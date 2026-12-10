# SPDX-License-Identifier: Apache-2.0
"""Study sites: a site that rate-limits (HTTP 429) or keeps timing out stops for
this sync, so one slow site cannot hold the daily pack. No network."""

from __future__ import annotations

import datetime as dt
import urllib.error
from pathlib import Path

from workgraph.agents import HubPaths
from workgraph.agents.study import sites

TODAY = dt.date(2026, 12, 10)
BODY = "Tokenization splits text into tokens the model reads. " * 30
PAGE = f"<html><head><title>T</title></head><body><main>{BODY}</main></body></html>"
URLS = [f"https://ex.com/guides/p{i:02d}" for i in range(10)]
MAP = (
    '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    + "".join(f"<url><loc>{u}</loc></url>" for u in URLS)
    + "</urlset>"
).encode()


class Web:
    def __init__(self, fail: dict[str, BaseException]) -> None:
        self.fail = fail
        self.calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url == "https://ex.com/robots.txt":
            return b"User-agent: *\nSitemap: https://ex.com/sitemap.xml\n"
        if url == "https://ex.com/sitemap.xml":
            return MAP
        if url in self.fail:
            raise self.fail[url]
        return PAGE.encode()


class _Status(urllib.error.URLError):
    """An HTTP answer with a status code, like ``HTTPError`` without its body."""

    def __init__(self, code: int) -> None:
        super().__init__(f"HTTP Error {code}")
        self.code = code


def _http(url: str, code: int) -> urllib.error.URLError:
    return _Status(code)


def _site(tmp_path: Path) -> tuple[HubPaths, dict[str, object]]:
    paths = HubPaths(tmp_path)
    sites.add(paths, "ex.com", ["guides/"], "expert")
    return paths, sites.load(paths)[0]


def _pages(web: Web) -> list[str]:
    return [u for u in web.calls if "/guides/" in u]


def test_rate_limited_site_stops_at_the_first_429(tmp_path: Path) -> None:
    paths, site = _site(tmp_path)
    web = Web({URLS[1]: _http(URLS[1], 429)})
    counts = sites.sync_site(paths, site, web, pause=0, today=TODAY)
    assert _pages(web) == URLS[:2]
    assert counts["kept"] == 1


def test_three_network_errors_in_a_row_stop_the_site(tmp_path: Path) -> None:
    paths, site = _site(tmp_path)
    web = Web({u: TimeoutError("read timed out") for u in URLS[2:]})
    sites.sync_site(paths, site, web, pause=0, today=TODAY)
    assert _pages(web) == URLS[: 2 + sites.NET_FAILS_IN_ROW]


def test_scattered_errors_and_http_errors_do_not_stop_the_site(tmp_path: Path) -> None:
    paths, site = _site(tmp_path)
    fail: dict[str, BaseException] = {
        URLS[0]: TimeoutError("t"),
        URLS[1]: TimeoutError("t"),
        URLS[2]: _http(URLS[2], 404),  # an answer from the site resets the streak
        URLS[3]: TimeoutError("t"),
        URLS[4]: TimeoutError("t"),
    }
    web = Web(fail)
    counts = sites.sync_site(paths, site, web, pause=0, today=TODAY)
    assert _pages(web) == URLS
    assert counts["kept"] == 5
