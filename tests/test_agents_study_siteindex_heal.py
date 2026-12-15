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


# ------------------------------------------- retries first, then a final state
def _row(con: Any, url: str, status: str, day: dt.date) -> None:
    con.execute(
        "INSERT INTO pages(url, status, fetched, depth) VALUES (?, ?, ?, 1)",
        (url, status, day.isoformat()),
    )


def test_retry_now_puts_passing_failures_first_and_blocked_pages_plain(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import siteindex_outage as outage

    h = "https://r.example.org"
    with store.connect(HubPaths(tmp_path), "r.example.org") as con:
        _row(con, f"{h}/", "ok", DAY)
        _row(con, f"{h}/short", "short", DAY)
        _row(con, f"{h}/blocked", "blocked", DAY)
        assert outage.retry_now(con) == 2
        prio = dict(con.execute("SELECT url, prio FROM queue").fetchall())
    assert prio[f"{h}/short"] == outage.RETRY_PRIO + outage.RETRY_BONUS
    assert prio[f"{h}/blocked"] == outage.RETRY_PRIO


def test_a_retry_put_back_by_a_burst_no_longer_goes_first(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_outage as outage

    with store.connect(HubPaths(tmp_path), "r.example.org") as con:
        store.enqueue(con, "https://r.example.org/a", 1, 1.9, "retry")
        store.enqueue(con, "https://r.example.org/b", 1, 0.8, "link")
        burst = outage.Burst()
        for q in store.pop(con, 2):
            store.done(con, q["url"])
            burst.hit(q)
        assert burst.requeue(con) == 2
        prio = dict(con.execute("SELECT url, prio FROM queue").fetchall())
    assert prio["https://r.example.org/a"] == outage.RETRY_PRIO
    assert prio["https://r.example.org/b"] == 0.8  # other pages as before


def test_new_final_states_are_not_failures() -> None:
    from workgraph.agents.study import siteindex_query as query

    for s in ("empty", "gaveup"):
        assert s in query.NOT_FAILED and s in query.OUTCOMES
    for s in ("short", "network", "blocked"):
        assert s not in query.NOT_FAILED


# ----------------------------------------------------- forwarding pages
def test_refresh_target() -> None:
    meta = '<META http-equiv="refresh" content="0;https://amzn.to/3Ik">'
    assert crawl.refresh_target("https://b.dk/ref/x", meta) == "https://amzn.to/3Ik"
    rel = '<meta http-equiv=refresh content="5; url=/new/p">'
    assert crawl.refresh_target("https://a.org/p", rel) == "https://a.org/new/p"
    assert crawl.refresh_target("https://a.org/p", "<meta name=x content=y>") == ""


def _crawl_one(tmp_path: Path, host: str, pages: dict[str, Any], whole: bool) -> Any:
    seeds = [u for u in pages if "/robots.txt" not in u and "sitemap" not in u]
    site = {
        "host": host,
        "url": f"https://{host}/",
        "seeds": seeds[:1],
        "whole": whole,
        "home": False,
        "bookmarks": 1,
    }
    web = Web(
        {
            f"https://{host}/robots.txt": b"User-agent: *\n",
            f"https://{host}/sitemap.xml": b'<?xml version="1.0"?>'
            b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>',
            **pages,
        }
    )
    crawl.crawl(HubPaths(tmp_path), site, max_pages=1, get=web, pause=0, today=DAY)
    return store.connect(HubPaths(tmp_path), host)


def test_a_forwarding_page_is_gone_and_its_new_address_on_site_is_read(
    tmp_path: Path,
) -> None:
    old, new = "https://f.example.org/old", "https://f.example.org/new"
    stub = (
        b'<html><head><meta http-equiv="refresh" content="0; url=/new"></head></html>'
    )
    page = f"<html><head><title>New</title></head><body><p>{LONG}</p></body></html>"
    with _crawl_one(
        tmp_path, "f.example.org", {old: stub, new: page.encode()}, True
    ) as con:
        row = store.page(con, old)
        assert row is not None and row["status"] == "gone"
        moved = store.page(con, new)
        assert moved is not None and moved["status"] == "ok" and moved["via"] == "moved"


def test_a_reader_page_with_nothing_on_it_is_empty_not_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def nothing(url: str, get: Any) -> readers.Page:
        raise readers.ReadError("short", "no LeetCode interview posts name acme")

    monkeypatch.setattr(readers, "read", nothing)
    url = "https://leetcode.com/discuss/topic/interview/acme/"
    with _crawl_one(tmp_path, "leetcode.com", {url: b""}, False) as con:
        row = store.page(con, url)
        assert row is not None and row["status"] == "empty"


def test_a_plain_page_reader_short_stays_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def nothing(url: str, get: Any) -> readers.Page:
        raise readers.ReadError("short", "")

    monkeypatch.setattr(readers, "read", nothing)
    url = "https://js.example.org/notes/1"
    with _crawl_one(tmp_path, "js.example.org", {url: b""}, False) as con:
        row = store.page(con, url)
        assert row is not None and row["status"] == "short"  # may need the browser


# ------------------------------------------ forwarding pages, more shapes
def test_refresh_target_content_first_and_quarto_alias() -> None:
    # 11ty (industrialempathy.com): content= before http-equiv=, URL='...'
    first = "<meta content=\"0;URL='https://v.example/blog/x'\" http-equiv=refresh>"
    assert (
        crawl.refresh_target("https://i.example/p/", first)
        == "https://v.example/blog/x"
    )
    # Quarto alias page (fast.ai): forwards in script, relative path
    quarto = 'var redirects = {"":"../../../../posts/2016-10-08-curriculum.html"};'
    assert (
        crawl.refresh_target("https://www.f.example/2016/10/08/curriculum/", quarto)
        == "https://www.f.example/posts/2016-10-08-curriculum.html"
    )
    # a real page that names "redirects" elsewhere is not a forward
    assert crawl.refresh_target("https://a.org/p", "<p>var x = {}</p>") == ""


def test_short_pages_are_read_again_once(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "s.example") as con:
        for u, st in (("https://s.example/a", "short"), ("https://s.example/b", "ok")):
            store.save_page(con, {"url": u, "status": st, "fetched": "2026-12-12"})
        assert crawl.requeue_forwards(con, "2026-12-15") == 1
        assert [r[0] for r in con.execute("SELECT url FROM queue")] == [
            "https://s.example/a"
        ]
        con.execute("DELETE FROM queue")
        assert crawl.requeue_forwards(con, "2026-12-16") == 0  # once per index
