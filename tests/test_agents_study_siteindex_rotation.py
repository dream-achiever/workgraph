# SPDX-License-Identifier: Apache-2.0
"""Site index health fixes (2026-12-11): no site starves in the planner, a
skipped site is never "new bookmarks first", a bot-check or block page is
never kept as content, and a page behind a bot block is read from the
Internet Archive."""

from __future__ import annotations

import datetime as dt
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex import LONG, FakeWeb, _http, _page
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_newmarks as newmarks
from workgraph.agents.study import siteindex_planner as planner
from workgraph.agents.study import siteindex_render as render
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.bookmarks_readers import ReadError

DAY = dt.date(2026, 12, 11)
GAPS = {"offer/dsa": 1.0}


def _index(paths: HubPaths, host: str, last: str | None, queued: bool) -> None:
    with store.connect(paths, host) as con:
        if last:
            store.set_meta(con, "last_run", {"day": last})
        if queued:
            store.enqueue(con, f"https://{host}/next", 1, 1.0, "")


# ----------------------------------------------------------------- planner
def test_a_site_waiting_too_long_goes_before_higher_value_sites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    old = (DAY - dt.timedelta(days=planner.STALE_DAYS)).isoformat()
    _index(paths, "top.com", DAY.isoformat(), True)  # read today, high value
    _index(paths, "starved.com", old, True)  # low value, waiting for days
    _index(paths, "empty.com", old, False)  # waiting, but nothing left to read
    _index(paths, "recent.com", (DAY - dt.timedelta(days=1)).isoformat(), True)
    value = {
        "top.com": 0.09,
        "recent.com": 0.05,
        "starved.com": 0.002,
        "empty.com": 0.03,
    }
    for host, v in value.items():  # each site's value for the gaps, stubbed
        with store.connect(paths, host) as con:
            store.set_meta(con, "test_value", v)
    monkeypatch.setattr(
        planner,
        "_counts",
        lambda con: {"ok": 0, "test_value": float(store.get_meta(con, "test_value"))},
    )
    monkeypatch.setattr(planner, "_value", lambda c, gaps: (c["test_value"], 1.0))
    hosts = ("top.com", "recent.com", "starved.com", "empty.com")
    sites: list[dict[str, Any]] = [{"host": h} for h in hosts]
    sites += [{"host": "daily.com", "daily": True}]
    got = planner.order(paths, sites, GAPS, today=DAY)
    assert [s["host"] for s in got] == [
        "daily.com",  # daily sites stay first
        "starved.com",  # then the site that waited STALE_DAYS with pages left
        "top.com",
        "recent.com",
        "empty.com",  # stale but nothing queued: value order
    ]
    assert got[1]["stale"] is True and got[4]["stale"] is False


def test_a_site_one_day_short_of_stale_keeps_its_value_order(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    day = (DAY - dt.timedelta(days=planner.STALE_DAYS - 1)).isoformat()
    _index(paths, "x.com", day, True)
    with store.connect(paths, "x.com") as con:
        assert planner._stale(con, DAY) is False
    _index(paths, "never.com", None, True)  # never run by the job
    with store.connect(paths, "never.com") as con:
        assert planner._stale(con, DAY) is False


def test_no_gaps_order_is_unchanged(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _index(paths, "b.com", "2026-11-01", True)
    sites = [{"host": "a.com"}, {"host": "b.com"}]
    assert planner.order(paths, list(sites), {}, today=DAY) == sites


# ------------------------------------------------------- new bookmarks first
def test_a_skipped_site_is_never_new_bookmarks_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    shop, blog = "https://shop.example/item", "https://eng.example/raft"
    monkeypatch.setattr(newmarks, "fresh_urls", lambda p, d: {shop, blog})
    chosen = [
        {"host": "other.example", "seeds": []},
        {"host": "shop.example", "seeds": [shop]},
        {"host": "eng.example", "seeds": [blog]},
    ]
    signin.choose(paths, "shop.example", "skip")
    got = newmarks.first(paths, chosen, DAY)
    assert [s["host"] for s in got] == ["eng.example", "other.example", "shop.example"]
    assert not got[2].get("fresh")


# ------------------------------------------------------------ block pages
@pytest.mark.parametrize(
    "title",
    ["Attention Required! | Cloudflare", "Just a moment...", "Access denied"],
)
def test_block_page_titles_are_refused(title: str) -> None:
    with pytest.raises(ReadError) as e:
        render.refuse_block("https://x.com/a", title)
    assert e.value.reason == "blocked"


@pytest.mark.parametrize(
    "title",
    [
        "Fixing Access denied errors in S3 bucket policies",
        "Attention is all you need",
        "Flash attention explained",
        "",
    ],
)
def test_real_article_titles_are_kept(title: str) -> None:
    render.refuse_block("https://x.com/a", title)  # no error


def test_rendered_cloudflare_block_page_is_a_bot_check() -> None:
    page = (
        "<title>Attention Required! | Cloudflare</title>"
        "<h1>Sorry, you have been blocked</h1>"
    )
    assert render._BOT_CHECK.search(page)


# ----------------------------------------------- blocked pages from archive
H = "https://blocked.example.org"


SITEMAP = (
    b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/'
    b'sitemap/0.9"></urlset>'
)


class Web(FakeWeb):
    """``FakeWeb`` whose missing pages raise a 404 with no open body."""

    def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
        if url not in self.pages:
            self.calls.append((url, dict(private or {})))
            raise urllib.error.HTTPError(url, 404, "x", {}, None)  # type: ignore[arg-type]
        return super().__call__(url, private)


def _blocked_site(paths: HubPaths, seeds: list[str]) -> dict[str, object]:
    return {
        "host": "blocked.example.org",
        "url": f"{H}/",
        "seeds": seeds,
        "whole": True,
        "home": False,
        "bookmarks": 0,
    }


def test_a_bot_blocked_page_is_read_from_the_archive(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    a403, ablock, gone = f"{H}/posts/a", f"{H}/posts/b", f"{H}/posts/c"
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            a403: _http(a403, 403),
            f"{crawl.WAYBACK}{a403}": _page(
                "Raft", f"<h1>Raft consensus</h1><p>{LONG}</p>"
            ),
            # a 200 answer that is Cloudflare's block page
            ablock: b"<html><head><title>Attention Required! | Cloudflare</title>"
            b"</head><body>blocked</body></html>",
            f"{crawl.WAYBACK}{ablock}": _page("Paxos", f"<h1>Paxos</h1><p>{LONG}</p>"),
            gone: _http(gone, 403),  # blocked and no archive copy
        }
    )
    site = _blocked_site(paths, [a403, ablock, gone])
    got = crawl.crawl(paths, site, max_pages=10, get=web, pause=0, today=DAY)
    assert got["archived"] == 2
    with store.connect(paths, "blocked.example.org", create=False) as con:
        for u in (a403, ablock):
            row = store.page(con, u)
            assert row is not None
            assert row["status"] == "ok" and row["archived"] == 1
            assert "Cloudflare" not in (row["title"] or "")
        # no archive copy: stays blocked, so the daily retry still applies
        left = store.page(con, gone)
        assert left is not None and left["status"] == "blocked"
        assert "blocked" in crawl.RETRY


def test_429_still_stops_the_site_without_the_archive(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    u = f"{H}/posts/a"
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            u: _http(u, 429),
        }
    )
    got = crawl.crawl(
        paths, _blocked_site(paths, [u]), max_pages=5, get=web, pause=0, today=DAY
    )
    assert "429" in got["stopped"]
    assert not any(c[0].startswith(crawl.WAYBACK) for c in web.calls)
