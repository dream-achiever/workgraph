# SPDX-License-Identifier: Apache-2.0
"""Every product company's engineering blog is indexed, bookmarked or not."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_companies as companies
from workgraph.agents.study import siteindex_sources as sources
from workgraph.agents.study.siteindex_company_blogs import (
    BLOGS,
    NOT_PRODUCT,
    product_blogs,
)
from workgraph.agents.study.siteindex_seedpacks import PACKS


def test_product_blogs_skip_consulting_and_split_whole_from_path() -> None:
    got = dict(product_blogs())
    assert got["https://slack.engineering/"] is True  # own host: whole site
    assert got["https://www.anthropic.com/engineering"] is False  # a path only
    assert got["https://medium.com/airbnb-engineering"] is False
    for brand in NOT_PRODUCT:
        assert BLOGS[brand][1] not in got
    # a blog on a career website (careersatdoordash.com) is never read
    assert "https://careersatdoordash.com/engineering-blog/" not in got
    assert len(got) == len(BLOGS) - len(NOT_PRODUCT) - 1


def test_eng_blogs_pack_carries_every_product_blog_and_its_old_entries() -> None:
    urls = {u for u, _ in PACKS["eng-blogs"]}
    assert {u for u, _ in product_blogs()} <= urls
    assert "https://sre.google/sre-book/" in urls  # curated entries kept


def test_pack_rows_reach_candidates_without_a_bookmark(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    sources.add_pack(paths, "eng-blogs")
    rows = {r["host"]: r for r in sources.extra_sites(paths)}
    assert rows["stripe.dev"]["seeds"] == ["https://stripe.dev/blog/topic/engineering"]
    assert rows["stripe.dev"]["whole"] is False
    assert rows["engineering.zalando.com"]["whole"] is True
    # Medium-hosted blogs share one medium.com row, each blog a seed
    assert "https://medium.com/airbnb-engineering" in rows["medium.com"]["seeds"]


def test_company_swap_still_uses_the_moved_registry() -> None:
    assert companies.blog_for("uber.com") == BLOGS["uber"][1]
    assert (
        companies.blog_for("stripe.com") == "https://stripe.dev/blog/topic/engineering"
    )
    assert companies.blog_for("datadoghq.com") == BLOGS["datadog"][1]
