# SPDX-License-Identifier: Apache-2.0
"""Failed site-index pages that a retry alone never heals (2026-12-12):
web pages over the download cap, Stack Exchange questions behind a bot block,
and a university's news pages."""

from __future__ import annotations

import datetime as dt
import io
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import bookmarks_readers as readers
from workgraph.agents.study import feeds
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_http as http
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 12)
Q = "https://cs.stackexchange.com/questions/160898/why-virtual-memory"


LONG = " ".join(["Virtual memory isolates processes and pages to disk."] * 20)


class Web:
    """Pages by URL; a missing page is a 404 with no open body."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages

    def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
        got = self.pages.get(url)
        if got is None:
            raise urllib.error.HTTPError(url, 404, "x", {}, None)  # type: ignore[arg-type]
        if isinstance(got, BaseException):
            raise got
        return bytes(got)


def _blocked(url: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, 403, "x", {}, io.BytesIO(b""))  # type: ignore[arg-type]


# ------------------------------------------------------------ page too large
def test_a_web_page_over_the_cap_is_cut_and_other_bodies_still_raise() -> None:
    big = b"x" * (feeds.MAX_BYTES + 1)
    assert feeds.too_large(big, "text/html; charset=utf-8", True) == big[:-1]
    with pytest.raises(ValueError, match="too large"):  # a feed: as before
        feeds.too_large(big, "application/xml", True)
    with pytest.raises(ValueError, match="too large"):  # cut off: as before
        feeds.too_large(big, "text/html", False)
    assert feeds.too_large(b"small", "application/xml", False) == b"small"


def test_the_site_index_fetch_cuts_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def fake(url: str, private: Any = None, cut: bool = False) -> bytes:
        seen.append((url, private, cut))
        return b"ok"

    monkeypatch.setattr(feeds, "fetch", fake)
    assert http.page("https://a.example/p", {"Cookie": "c"}) == b"ok"
    assert seen == [("https://a.example/p", {"Cookie": "c"}, True)]


# ------------------------------------------------- Stack Exchange official API
def test_a_blocked_stack_exchange_question_is_read_through_its_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def api(url: str, get: Any) -> readers.Page:
        asked.append(url)
        return readers.Page("Why virtual memory?", LONG, "stackexchange")

    monkeypatch.setattr(readers, "read", api)
    web = Web(
        {
            "https://cs.stackexchange.com/robots.txt": b"User-agent: *\n",
            "https://cs.stackexchange.com/sitemap.xml": b'<?xml version="1.0"?>'
            b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>',
            Q: _blocked(Q),
        }
    )
    site = {
        "host": "cs.stackexchange.com",
        "url": "https://cs.stackexchange.com/",
        "seeds": [Q],
        "whole": True,
        "home": False,
        "bookmarks": 1,
    }
    crawl.crawl(HubPaths(tmp_path), site, max_pages=1, get=web, pause=0, today=DAY)
    assert asked == [Q]
    with store.connect(HubPaths(tmp_path), "cs.stackexchange.com") as con:
        row = store.page(con, Q)
        assert row is not None and row["status"] == "ok"


def test_only_sites_with_an_official_api_are_read_that_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(url: str, get: Any) -> readers.Page:
        raise readers.ReadError("short", "empty")

    monkeypatch.setattr(readers, "read", boom)
    assert crawl._api_read("https://netflixtechblog.com/a-post-1a2b", Web({})) is None
    assert crawl._api_read(Q, Web({})) is None  # the API failed: no page


# ----------------------------------------------------------- campus news
@pytest.mark.parametrize(
    ("url", "news"),
    [
        ("https://www.cs.jhu.edu/hub_news/cyclists/", True),
        ("https://www.cs.jhu.edu/news/award", True),
        ("https://www.cl.cam.ac.uk/events/talk", True),
        ("http://www.cs.jhu.edu/~yairamir/cs418/os4/sld013.htm", False),
        ("https://github.blog/news-insights/post", False),
        ("https://www.anthropic.com/news/claude", False),  # not a university
        ("https://openedu.com/news/x", False),
    ],
)
def test_campus_news(url: str, news: bool) -> None:
    assert crawl.campus_news(url) is news


def test_campus_news_is_out_of_scope_unless_bookmarked() -> None:
    mark = "https://www.cs.jhu.edu/news/lecture-notes"
    site = {"host": "cs.jhu.edu", "seeds": [mark], "whole": True}
    assert not crawl._in_scope("https://www.cs.jhu.edu/hub_news/methane/", site)
    assert crawl._in_scope(mark, site)
    assert crawl._in_scope("https://www.cs.jhu.edu/~prof/os/notes.html", site)
