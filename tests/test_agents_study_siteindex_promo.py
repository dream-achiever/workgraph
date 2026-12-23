# SPDX-License-Identifier: Apache-2.0
"""Only content that fits the latest goal is indexed: never promotional,
marketing or paid pages, never a page that only lists goal pages
(``siteindex_promo``, ``siteindex_goal_index``, mandatory note 2026-12-23)."""

from __future__ import annotations

from pathlib import Path

import pytest

from test_agents_study_siteindex_goal import (
    LESSONS,
    B,
    FakeWeb,
    H,
    _crawl,
    _goal,
    _page,
    _paths,
    _words,
    site_pages,
)
from test_agents_study_siteindex_goal_index import _goal_only, _where
from workgraph.agents.study import siteindex_goal_index as gidx
from workgraph.agents.study import siteindex_promo as promo
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store


@pytest.mark.parametrize(
    ("url", "title"),
    [  # seen in the real index, 2026-12-23
        ("https://www.digitalocean.com/products/kubernetes", "Managed Kubernetes"),
        ("https://x.com/k8s", "Managed Kubernetes | Starting at $12/mo."),
        ("https://www.levels.fyi/compare/levels-fyi-vs-blind/", "Salary data"),
        ("https://www.lakera.ai/customer/securing-dropbox", "Securing Dropbox"),
        ("https://x.com/webinars/scaling-postgres", "Scaling Postgres"),
        ("https://x.com/pricing", "Plans"),
        ("https://x.com/a", "Pricing | Acme"),
        ("https://x.com/a", "Get 30% off the system design course"),
        ("https://x.com/a", "Book a demo of our observability platform"),
        ("https://x.com/a", "How Acme cut latency: a customer story"),
        ("https://x.com/a", "Acme raises $50M Series B funding"),
        ("https://x.com/course/sd/premium/lesson-4", "Sharding"),
    ],
)
def test_promotional_pages_are_named(url: str, title: str) -> None:
    assert promo.why(url, title).startswith("promotional")


@pytest.mark.parametrize(
    ("url", "title"),
    [  # lessons that share a word with marketing
        ("https://aiven.io/docs/products/postgresql/howto/x", "Manage extensions"),
        ("https://thita.ai/system-design/case-study/design-rate-limiter", "Rate"),
        ("https://x.com/lld/parking-lot", "Design a Parking Lot Pricing System"),
        ("https://x.com/sd/uber", "How Uber does surge pricing"),
        ("https://x.com/docs/upgrade/postgres-16", "Upgrade to PostgreSQL 16"),
        ("https://x.com/graphql/subscriptions", "GraphQL subscriptions"),
        ("https://x.com/raft/membership", "Raft cluster membership changes"),
        ("https://x.com/blog/event-sourcing", "Event sourcing in practice"),
        ("https://x.com/go/concurrency", "Go concurrency patterns"),
        ("https://neetcode.io/solutions/snakes-and-ladders", "Snakes and Ladders"),
        ("https://x.com/blog/lld-coupons", "Design (LLD) coupon system for Zepto"),
        ("https://x.com/p/saas", "I replaced a $120/year micro-SaaS in 20 minutes"),
    ],
)
def test_lessons_that_share_a_word_with_marketing_stay(url: str, title: str) -> None:
    assert promo.why(url, title, _words("sharding replicas", 200)) == ""


def test_a_paid_teaser_is_paid_content_and_a_long_lesson_is_not() -> None:
    teaser = "Sharding in practice. This post is for paid subscribers. Subscribe."
    assert promo.why("https://x.substack.com/p/s", "Sharding", teaser).startswith(
        "paid content"
    )
    lesson = _words("sharding replicas", 600) + " Upgrade to premium for more."
    assert len(lesson) > promo.TEASER_CHARS
    assert promo.why("https://x.com/p/s", "Sharding", lesson) == ""
    assert promo.why("https://x.com/p/s", "Sharding", None) == ""  # a link


def test_the_scorer_gives_promotional_pages_nothing_unless_marked_useful() -> None:
    g = _goal()
    url = f"{B}/products/sharding-course"
    row = {"url": url, "title": "Sharding course", "text": _words("sharding", 300)}
    page = score.best(score.page([g], row))
    assert page.content == 0.0 and page.hub == 0.0
    assert any("promotional" in w for w in page.why)
    assert score.link([g], url, "Sharding course").best == 0.0
    g.useful.append(url)  # your mark wins over the rule
    assert score.best(score.page([g], row)).content == 1.0


def test_only_content_that_fits_the_goal_is_indexed(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _goal_only(paths)
    pages = site_pages()
    pages[f"{B}/products/sd-pro"] = _page(
        "System design course | Starting at $19/mo", _words("sharding caching")
    )
    pages[f"{B}/"] = pages[f"{B}/"].replace(
        b"<a href='/account/'>",
        b"<a href='/products/sd-pro'>System design pro</a><a href='/account/'>",
    )
    got = _crawl(paths, FakeWeb(pages), [_goal()])
    lesson = _where(paths, f"{B}/courses/sd/{LESSONS[0][0]}")
    assert lesson["fts"] and lesson["nodes"] > 0
    # the tag page and the home page lead to the lessons: read for their
    # links (not dormant), never indexed
    for hub in (f"{B}/tag/sharding", f"{B}/"):
        w = _where(paths, hub)
        assert w["status"] == "ok" and w["dormant"] == 0 and not w["fts"]
        assert w["nodes"] == 0
    # the product page is never indexed (not read for the goal, or hidden)
    assert not _where(paths, f"{B}/products/sd-pro")["fts"]
    with store.connect(paths, H, create=False) as con:
        assert gidx.count(con) >= 2  # off-goal and listing pages kept out
        # the off-goal count of the crawl is only pages that fit no goal
        n_dormant = con.execute(
            "SELECT COUNT(*) FROM pages WHERE status='ok' AND dormant=1"
        ).fetchone()[0]
    assert got["off_goal"] <= n_dormant


def test_settle_hides_a_hub_page_without_counting_it_off_goal(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    url = f"{B}/tag/x"
    with store.connect(paths, H) as con:
        store.save_page(
            con, {"url": url, "title": "X", "status": "ok", "text": "x lists"}
        )
        con.execute("INSERT INTO fts(url, title, headings, text) VALUES (?,?,?,?)",
                    (url, "X", "", "x"))  # fmt: skip
        store.update_page(con, url, content=0.1, hub=0.9, dormant=0, goal_ver="v")
        assert gidx.settle(con, url) is False  # hidden, not off-goal
        assert con.execute("SELECT 1 FROM fts WHERE url=?", (url,)).fetchone() is None
        store.update_page(con, url, content=0.9)  # fits again: back in
        assert gidx.sync(con)["back"] == 1
