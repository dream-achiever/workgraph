# SPDX-License-Identifier: Apache-2.0
"""Medium-hosted blogs answer page reads with a bot block (403) but serve their
public ``/feed``: a blocked page is read from that feed before the archive."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from test_agents_study_siteindex import LONG, _http
from test_agents_study_siteindex_rotation import SITEMAP, Web
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_medium as medium
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 12)
H = "https://techblog.example.com"
NEW = f"{H}/raft-in-practice-28ba6b9b08f1"
OLD = f"{H}/paxos-made-simple-b5f3e838b56d"


def _feed(host: str, posts: list[tuple[str, str, str]]) -> bytes:
    items = "".join(
        f"<item><title><![CDATA[{title}]]></title>"
        f"<link>{link}?source=rss----2615bd06b42e---4</link>"
        f'<guid isPermaLink="false">https://medium.com/p/{pid}</guid>'
        f"<content:encoded><![CDATA[<h3>{title}</h3><p>{LONG}</p>]]>"
        "</content:encoded></item>"
        for link, pid, title in posts
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<title><![CDATA[Tech - Medium]]></title><link>{host}</link>"
        f"<generator>Medium</generator>{items}</channel></rss>"
    ).encode()


def test_feed_urls_for_medium_and_custom_domains() -> None:
    assert medium.feed_url(NEW) == f"{H}/feed"
    assert medium.feed_url(f"{H}/tagged/kafka") == f"{H}/feed/tagged/kafka"
    assert (
        medium.feed_url("https://medium.com/airbnb-engineering/x-1a2b3c4d5e6f")
        == "https://medium.com/feed/airbnb-engineering"
    )
    assert medium.feed_url("https://medium.com/@jane/post-1a2b3c4d") == (
        "https://medium.com/feed/@jane"
    )
    assert medium.feed_url("https://medium.com/") == ""
    assert medium.post_id(NEW) == "28ba6b9b08f1"
    assert medium.post_id(f"{H}/about") == ""
    assert medium._listing(f"{H}/") and medium._listing(f"{H}/tagged/kafka")
    assert medium._listing("https://medium.com/airbnb-engineering")
    assert not medium._listing(f"{H}/cheatsheet")
    assert not medium._listing("https://medium.com/airbnb-engineering/docs")


def test_a_non_medium_feed_is_not_used() -> None:
    web = Web({f"{H}/feed": b"<rss><channel><generator>WordPress</generator>"})
    feeds = medium.Feeds(web)
    assert feeds.read(NEW) is None
    assert feeds.read(OLD) is None
    assert feeds.cache == {f"{H}/feed": None}  # asked once, then remembered


def _site(seeds: list[str]) -> dict[str, object]:
    return {
        "host": "techblog.example.com",
        "url": f"{H}/",
        "seeds": seeds,
        "whole": True,
        "home": False,
        "bookmarks": 0,
    }


def test_blocked_posts_and_home_are_read_from_the_medium_feed(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    other = f"{H}/consistent-hashing-0a1b2c3d4e5f"
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            f"{H}/": _http(f"{H}/", 403),
            f"{H}/docs": _http(f"{H}/docs", 403),  # a guessed path
            NEW: _http(NEW, 403),
            OLD: _http(OLD, 403),  # too old for the feed, no archive copy
            other: _http(other, 403),
            f"{H}/feed": _feed(
                H,
                [
                    (NEW, "28ba6b9b08f1", "Raft in practice"),
                    (other, "0a1b2c3d4e5f", "Consistent hashing"),
                ],
            ),
        }
    )
    got = crawl.crawl(
        paths,
        _site([f"{H}/", f"{H}/docs", NEW, OLD]),
        max_pages=10,
        get=web,
        pause=0,
        today=DAY,
    )
    assert got["archived"] == 0
    with store.connect(paths, "techblog.example.com", create=False) as con:
        row = store.page(con, NEW)
        assert row is not None and row["status"] == "ok"
        assert row["title"] == "Raft in practice" and row["archived"] == 0
        home = store.page(con, f"{H}/")
        assert home is not None and home["title"] == "Latest posts: Tech"
        # the home page listed the feed's posts: the other post was queued, read
        nxt = store.page(con, other)
        assert nxt is not None and nxt["status"] == "ok"
        guess = store.page(con, f"{H}/docs")  # not a copy of the feed
        assert guess is not None and guess["status"] == "blocked"
        # not in the feed and no archive copy: stays blocked for the retries
        left = store.page(con, OLD)
        assert left is not None and left["status"] == "blocked"
    # one feed download for the whole run
    feed_reads = [u for u, _ in web.calls if u == f"{H}/feed"]
    assert len(feed_reads) <= 1
