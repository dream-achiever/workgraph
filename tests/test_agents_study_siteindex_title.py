"""A page titled only "Medium" (a Medium post rendered in the study browser),
the site's brand or nothing gets its real title; real titles stay."""

from __future__ import annotations

from workgraph.agents.study.siteindex_extract import extract
from workgraph.agents.study.siteindex_title import better, generic

POST = "https://engineering.klarna.com/actor-ensuring-thread-safety-in-concurrent-code-2b1090194150"


def test_medium_title_takes_the_heading_the_slug_names() -> None:
    heads = ["Klarna Engineering", "Actor: Ensuring thread safety in concurrent code"]
    assert better(POST, "Medium", heads) == heads[1]


def test_publication_name_is_skipped_when_the_slug_does_not_match() -> None:
    url = "https://netflixtechblog.com/dynamically-splitting-wide-partitions-in-cassandra-0eded064f456"
    heads = ["Netflix TechBlog", "Dynamic Repartitioning for Time Series", "Intro"]
    assert better(url, "Medium", heads) == heads[1]


def test_og_title_wins_in_rendered_html() -> None:
    raw = (
        '<html><head><title>Medium</title><meta property="og:title" '
        'content="Actor: Ensuring thread safety"></head><body>'
        "<h2>Klarna Engineering</h2><h1>Actor</h1><p>text</p></body></html>"
    )
    assert extract(POST, raw).title == "Actor: Ensuring thread safety"


def test_real_titles_and_home_pages_are_kept() -> None:
    assert not generic(POST, "Actor: Ensuring thread safety")
    assert (
        better("https://www.cerebras.ai/", "Cerebras", ["The fastest AI"]) == "Cerebras"
    )
    assert not generic("https://x.com/index.html", "X")
    # a non-Latin title is not the brand
    assert not generic("https://zilliz.com/jp/learn/a", "ベクトルデータベース - Zilliz")


def test_brand_title_needs_a_sure_pick() -> None:
    url = "https://www.cerebras.ai/blog/lessons-learned-from-building-multi-agent-workflows"
    heads = ["Lessons learned from building multi-agent workflows", "Welcome"]
    assert better(url, "Cerebras", heads) == heads[0]
    # a listing page: the first heading is not its title
    assert better(
        "https://codingcards.org/articles", "Coding Cards", ["Abbreviated"]
    ) == ("Coding Cards")
    # filler words alone do not match a slug
    url = "https://towardsdatascience.com/how-to-web-scrape-with-python-in-4-minutes-bc49186a8460"
    assert better(url, "Towards Data Science", ["How to Map USGS Data in Python"]) == (
        "Towards Data Science"
    )


def test_files_and_feeds_keep_an_empty_title() -> None:
    assert better("https://jvns.ca/atom.xml", "", ["step 1: cut it open"]) == ""
