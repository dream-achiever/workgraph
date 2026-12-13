# SPDX-License-Identifier: Apache-2.0
"""Scorer fixes from the random audit of the real index (2026-12-13): each
case is a stored page the index counted as on-goal that is not a lesson,
next to the page of the same shape that must keep counting."""

from __future__ import annotations

from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_offtrack as offtrack
from workgraph.agents.study import siteindex_score as score

TEXT = (
    "Consistent hashing spreads keys over a ring so that adding a node moves "
    "few keys. Sharding, replication and caching at scale in distributed "
    "systems; load balancing and partition tolerance under the CAP theorem. "
) * 6


def _goal(preset: str = "system-design") -> gm.Goal:
    return gm.from_text(f"offer/{preset}", "", preset=preset)


def _page(url: str, title: str, text: str = TEXT, kind: str = "post") -> score.Score:
    row = {
        "url": url,
        "title": title,
        "headings": ["Consistent hashing", "Sharding"],
        "text": text,
        "kind": kind,
    }
    return score.best(score.page([_goal()], row))


# --- list pages are hubs, not articles -------------------------------------


def test_tag_and_category_pages_are_not_articles() -> None:
    for url in (
        "https://www.heroku.com/blog/category/engineering/",
        "https://discord.com/category/engineering",
        "https://weaviate.io/blog/tags/engineering",
        "https://blog.example.com/page/3",
        "https://blog.example.com/2024/05/",
    ):
        s = _page(url, "Distributed systems: consistent hashing and sharding")
        assert s.content == score.LISTING_CAP, url
        assert any("not an article" in w for w in s.why)


def test_a_list_page_keeps_its_hub_score() -> None:
    row = {
        "url": "https://blog.example.com/tags/sharding",
        "title": "Sharding",
        "headings": [],
        "text": TEXT,
        "kind": "post",
        "links": [
            (f"https://blog.example.com/consistent-hashing-{i}", "Consistent hashing")
            for i in range(5)
        ],
    }
    s = score.best(score.page([_goal()], row))
    assert s.content <= score.LISTING_CAP
    assert s.hub >= score.RELEVANT


def test_titles_of_post_lists_and_blog_homes() -> None:
    for title in (
        "60 posts tagged with engineering",
        "Latest posts: MySQL in Razorpay Engineering on Medium",
        "Software Engineering Archives",
        "Discord Blog",
        "Robinhood Engineering Blog",
        "Engineering",
    ):
        assert score.listing_page("https://x.example/a", title), title


def test_articles_are_not_lists() -> None:
    for url, title in (
        ("https://x.example/consistent-hashing", "Consistent hashing explained"),
        ("https://x.example/why-we-blog", "Why we write an engineering blog"),
        ("https://x.example/archive-design", "Designing an archive service"),
        # a blog that titles every post with its own name: the dated address wins
        (
            "http://blog.cleancoder.com/uncle-bob/2012/05/15/NODB.html",
            "Clean Coder Blog",
        ),
    ):
        assert score.listing_page(url, title) == "", (url, title)
    s = _page("https://x.example/consistent-hashing", "Consistent hashing at scale")
    assert s.content >= score.RELEVANT


# --- release notes -----------------------------------------------------------


def test_release_notes_and_changelogs_are_off_track() -> None:
    g = _goal("ai-engineer")
    for title in (
        "Release: llm-mistral 0.16",
        "Svix Changelog February 2026",
        "Arize Release Notes: Prompt Hub, Managed Code Evaluators and More",
    ):
        f, why = offtrack.penalty(g, title)
        assert f == offtrack.OFF and "release note" in why, title


def test_articles_about_releasing_stay() -> None:
    g = _goal("backend")
    for title in (
        "Release Management for Microservices: Multirepo vs Monorepo",
        "LLM 0.27, the annotated release notes: GPT-5 and improved tool calling",
    ):
        assert offtrack.penalty(g, title) == (1.0, ""), title


def test_a_goal_about_changelogs_keeps_them() -> None:
    g = gm.from_text("docs", "writing release notes and a changelog people read")
    assert offtrack.penalty(g, "Svix Changelog February 2026")[0] == 1.0


# --- another language's variant page -----------------------------------------


def test_a_catalogue_page_for_another_language_is_off_track() -> None:
    g = _goal("lld")
    for url in (
        "https://refactoring.guru/design-patterns/abstract-factory/swift/example",
        "https://sourcemaking.com/design_patterns/decorator/php",
        "https://sourcemaking.com/design_patterns/private_class_data/c-sharp-dot-net",
        "https://refactoring.guru/design-patterns/adapter/typescript/example",
    ):
        f, why = offtrack.penalty(g, "Design pattern", url)
        assert f == offtrack.OFF and "another language" in why, url


AF = "https://refactoring.guru/design-patterns/abstract-factory"


def test_goal_languages_and_concept_titles_stay() -> None:
    g = _goal("lld")
    for url, title in (
        (f"{AF}/java/example", ""),
        (
            "https://refactoring.guru/design-patterns/abstract-factory/python/example",
            "",
        ),
        (f"{AF}/go/example", ""),
        (f"{AF}/cpp/example", ""),
        ("https://x.example/hoare-vs-mesa-monitors", "Monitors in C# Concurrency"),
    ):
        assert offtrack.penalty(g, title, url) == (1.0, ""), url


def test_a_goal_that_names_the_language_keeps_it() -> None:
    g = gm.from_text("ios", "swift design patterns for iOS apps")
    url = "https://refactoring.guru/design-patterns/builder/swift/example"
    assert offtrack.penalty(g, "Builder", url)[0] == 1.0


def test_links_to_another_language_are_not_fetched() -> None:
    url = "https://sourcemaking.com/design_patterns/strategy/php"
    s = score.link([_goal("lld")], url, "Strategy design pattern")
    java = score.link(
        [_goal("lld")],
        "https://sourcemaking.com/design_patterns/strategy/java",
        "Strategy design pattern",
    )
    assert s.content < java.content
    assert any("another language" in w for w in s.why)
