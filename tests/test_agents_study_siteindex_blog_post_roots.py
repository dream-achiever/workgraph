# SPDX-License-Identifier: Apache-2.0
"""A company blog whose blog URL is a listing page reads the posts it lists,
which live outside the listing's path (ADR-0077 §39, 2026-12-25).

uber.com/blog/engineering/ lists 765 posts at /blog/<slug>/; the page-by-page
scope took only pages under /blog/engineering/, so the blog read its listing
and stopped at "100%" with 0 posts (uber, stripe, databricks, discord, openai,
heroku, coinbase, monzo, notion, vercel, cockroachlabs).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import company_blogs as cb
from workgraph.agents.study.siteindex import crawl, store
from workgraph.agents.study.siteindex.seed import _in_scope


def _site(host: str, seeds: list[str]) -> dict[str, Any]:
    return {"host": host, "url": f"https://{host}/", "seeds": seeds, "whole": False}


def test_listing_blog_urls_give_the_post_root() -> None:
    assert cb.post_roots("https://stripe.dev/blog/topic/engineering") == ("/blog/",)
    assert cb.post_roots("https://www.databricks.com/blog/category/engineering") == (
        "/blog/",
    )
    assert cb.post_roots("https://www.heroku.com/blog/category/engineering/") == (
        "/blog/",
    )
    assert cb.post_roots("https://www.coinbase.com/blog/landing/engineering") == (
        "/blog/",
    )
    assert cb.post_roots("https://blog.twitch.tv/en/tags/engineering/") == ("/en/",)
    # posts elsewhere on the site: named in POST_ROOTS
    assert cb.post_roots("https://www.uber.com/blog/engineering/") == ("/blog/",)
    assert cb.post_roots("https://openai.com/news/engineering/") == ("/index/",)
    assert cb.post_roots("https://discord.com/category/engineering") == ("/blog/",)


def test_other_urls_keep_their_old_scope() -> None:
    # posts already sit under the blog's path
    assert cb.post_roots("https://www.datadoghq.com/blog/engineering/") == ()
    # a bookmarked tag page is not a known company blog: never widened
    assert cb.post_roots("https://medium.com/tag/system-design") == ()
    assert cb.post_roots("https://example.org/category/kafka/") == ()


def test_uber_posts_are_in_scope_with_or_without_a_locale() -> None:
    site = _site("uber.com", ["https://www.uber.com/blog/engineering/"])
    assert _in_scope("https://www.uber.com/blog/introducing-shard-manager/", site)
    assert _in_scope("https://www.uber.com/en-IN/blog/introducing-shard-manager/", site)
    # the listing links its posts as /<country>/<language>/blog/<slug>/
    assert _in_scope("https://www.uber.com/in/en/blog/velox-at-uber/", site)
    assert not _in_scope("https://www.uber.com/us/en/ride/", site)
    assert not _in_scope("https://www.uber.com/careers/list/123/", site)


def test_stripe_posts_in_scope_and_datadog_unchanged() -> None:
    stripe = _site("stripe.dev", ["https://stripe.dev/blog/topic/engineering"])
    assert _in_scope("https://stripe.dev/blog/fast-secure-builds-choose-two", stripe)
    assert not _in_scope("https://stripe.dev/docs/payments", stripe)
    datadog = _site("datadoghq.com", ["https://www.datadoghq.com/blog/engineering/"])
    assert _in_scope("https://www.datadoghq.com/blog/engineering/ebpf-x/", datadog)
    assert not _in_scope("https://www.datadoghq.com/blog/monitor-x/", datadog)


def test_listing_is_read_again_once_for_its_posts(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    url = "https://www.uber.com/blog/engineering/"
    site = _site("uber.com", [url])
    with store.connect(paths, "uber.com") as con:
        assert crawl.requeue_blog_listings(con, site, "2026-12-25") == 1
        row = con.execute("SELECT via, prio FROM queue").fetchone()
        assert row[0] == "refresh" and row[1] == 3.0  # read past the 30-day rule
        con.execute("DELETE FROM queue")
        assert crawl.requeue_blog_listings(con, site, "2026-12-26") == 0
    other = _site("datadoghq.com", ["https://www.datadoghq.com/blog/engineering/"])
    with store.connect(paths, "datadoghq.com") as con:
        assert crawl.requeue_blog_listings(con, other, "2026-12-25") == 0
        assert store.get_meta(con, crawl.BLOG_ROOTS_META) is None
