# SPDX-License-Identifier: Apache-2.0
"""Study sites: a site that rate-limits (HTTP 429) or keeps timing out stops for
this sync, so one slow site cannot hold the daily pack. No network."""

from __future__ import annotations

import datetime as dt
import urllib.error
from pathlib import Path

import pytest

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


def test_a_429_skips_the_host_for_the_rest_of_the_day(tmp_path: Path) -> None:
    # 2026-12-10 15:12: 38 "HTTP Error 429: Too Many Requests" from baeldung.com
    from workgraph.agents.study import site_pause

    today = dt.date.today()  # sync checks pauses against the real date
    paths, site = _site(tmp_path)
    logs: list[str] = []
    web = Web({URLS[0]: _http(URLS[0], 429)})
    sites.sync_site(paths, site, web, log=logs.append, pause=0, today=today)
    assert site_pause.paused(paths, today) == {"ex.com"}
    assert site_pause.paused(paths, today + dt.timedelta(days=1)) == set()
    assert "ex.com: rate limited; skipped for the rest of today" in "\n".join(logs)
    web2 = Web({})
    assert sites.sync(paths, web2, log=logs.append, online=lambda: True) == {}
    assert web2.calls == []  # paused: not asked again today


def test_the_time_limit_holds_inside_a_slow_site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2026-12-10: css-tricks.com read timeouts from 15:12 to 15:43, then
    # "sites: 5-min limit reached" - the limit was checked only between sites
    monkeypatch.setattr(sites.time, "sleep", lambda s: None)
    paths, _ = _site(tmp_path)
    now = [0.0]

    def slow(url: str) -> bytes:
        now[0] += 25.0  # each page answers after 25 s
        return Web({})(url)

    logs: list[str] = []
    out = sites.sync(
        paths, slow, log=logs.append, max_seconds=60, clock=lambda: now[0],
        resolves=lambda h: True,
    )  # fmt: skip
    assert out["ex.com"]["fetched"] < len(URLS)
    assert now[0] <= 60 + 3 * 25  # robots, sitemap, then pages until the limit
    assert any("time limit reached; the rest wait" in m for m in logs)


class Maps(Web):
    """Two sitemaps in robots.txt; ``fail`` may name either."""

    def __call__(self, url: str) -> bytes:
        if url == "https://ex.com/robots.txt":
            self.calls.append(url)
            return (
                b"User-agent: *\nSitemap: https://ex.com/a.xml\n"
                b"Sitemap: https://ex.com/b.xml\n"
            )
        if url == "https://ex.com/b.xml" and url not in self.fail:
            self.calls.append(url)
            return MAP
        return super().__call__(url)


def test_a_429_on_a_sitemap_stops_the_site_before_any_page(tmp_path: Path) -> None:
    # 2026-12-19 09:54: baeldung.com answered 429 on two sitemaps, then on a
    # page; health filed it as an http-429-loop. The first 429 now ends it.
    from workgraph.agents.study import site_pause

    today = dt.date.today()
    paths, site = _site(tmp_path)
    web = Maps({"https://ex.com/a.xml": _http("a", 429)})
    logs: list[str] = []
    counts = sites.sync_site(paths, site, web, log=logs.append, pause=0, today=today)
    assert web.calls == ["https://ex.com/robots.txt", "https://ex.com/a.xml"]
    assert counts["fetched"] == 0
    assert site_pause.paused(paths, today) == {"ex.com"}
    assert "ex.com: rate limited; skipped for the rest of today" in "\n".join(logs)


def test_a_sitemap_error_that_is_not_429_still_reads_the_next_one(
    tmp_path: Path,
) -> None:
    _, site = _site(tmp_path)
    web = Maps({"https://ex.com/a.xml": _http("a", 500)})
    _, urls, unreadable = sites.listing(site, web)
    assert unreadable == 1 and "https://ex.com/b.xml" in web.calls
    assert set(URLS) <= set(urls)  # unchanged: one bad sitemap, not a stop
