# SPDX-License-Identifier: Apache-2.0
"""Rules of the 2026-12-28 recheck: a vague word needs a second sign, some
page kinds are never lessons, an idea does not age, a page's place counts."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from workgraph.agents.study.siteindex import goal as gm
from workgraph.agents.study.siteindex import notlesson, quality, score, senses, terms


def _score(
    preset: str, title: str, text: str = "", url: str = "", **more: Any
) -> score.Score:
    g = gm.from_text(f"offer/{preset}", "", preset=preset)
    row = {
        "url": url or "https://example.org/post",
        "title": title,
        "headings": more.pop("heads", [title]),
        "text": text,
        "kind": more.pop("kind", "post"),
        **more,
    }
    return score.page([g], row)[g.name]


# --- vague words ----------------------------------------------------------


@pytest.mark.parametrize(
    ("preset", "title", "text"),
    [
        ("devops", "Molecular Networks", "Biology papers on molecular networks."),
        ("devops", "Introducing the Partner Network", "Our partners sell with us."),
        ("fde", "Record a demo", "Press record to make a demo."),
        ("devops", "Dual-booting Linux and Windows", "Make a partition, reboot."),
        ("cs-fundamentals", "The compiler will not save your React", "Props."),
    ],
)
def test_a_vague_word_alone_is_not_enough(preset: str, title: str, text: str) -> None:
    s = _score(preset, title, text)
    assert s.content < score.RELEVANT
    assert "vague word alone" in s.why


def test_a_second_topic_of_the_track_backs_a_vague_word() -> None:
    s = _score("devops", "Container networking", "How Kubernetes gives pods an IP.")
    assert s.content >= score.RELEVANT


def test_the_stored_meaning_backs_a_vague_word() -> None:
    row = {"meaning": {"offer/devops": 0.8}}
    assert _score("devops", "Network packets", "Hops.", **row).content >= 0.5
    row = {"meaning": {"offer/devops": 0.2}}
    assert _score("devops", "Network packets", "Hops.", **row).content < 0.5


def test_a_clear_word_is_enough_alone() -> None:
    assert _score("backend", "How Kafka works", "Logs.").content >= score.RELEVANT


def test_one_word_in_a_forum_question_is_vague() -> None:
    url = "https://forum.example.org/t/kafka-does-not-start/123"
    assert _score("backend", "Kafka does not start", "Help.", url).content < 0.5


def test_every_vague_word_is_a_topic_of_its_preset() -> None:
    for preset in senses.VAGUE:
        have = {tuple(t["stems"]) for t in gm.from_text("x", "", preset=preset).topics}
        assert senses.vague(preset) <= have, preset


# --- page kinds that are never lessons ------------------------------------

ENGLISH = "This is how the cache works and why you need it when the load grows. " * 9
FRENCH = "Les données sont dans le cache et la mémoire est pour une seule requête. " * 9


@pytest.mark.parametrize(
    ("url", "title", "text", "kind"),
    [
        ("/p/kafka/comments", "Comments - Kafka", "", "comments page"),
        ("/fr/redis", "Redis", "", "translated copy"),
        ("/redis-guide", "Redis", FRENCH, "written in another language"),
        ("/api/java/org/x/RedisCache.html", "RedisCache", "", "API reference"),
        ("/redis/x", "RedisCache (Spring Data 4.2 API)", "", "API reference"),
        ("/docs/ref/kafka_topic", "kafka_topic", "", "API reference"),
        ("/versions/0.21.0/cache.html", "Caching", "", "manual of one old version"),
        ("/marketplace/skills/demo", "demo", "", "catalogue or notice page"),
        ("/customers/acme", "Acme on Kafka", "", "customer or partner story"),
        ("/integrations/slack", "Slack", "", "product integration page"),
        ("/docs/x", "Create a cluster", "", "steps in a product's manual"),
        ("/blog/x", "Apache Kafka 4.2.0 Released", "", "notice, not a lesson"),
        (
            "/docs/routing",
            "Tracing",
            "This version is no longer maintained.",
            "retired product or old version",
        ),
    ],
)
def test_kinds_that_are_never_lessons(
    url: str, title: str, text: str, kind: str
) -> None:
    full = "https://example.org" + url
    assert notlesson.why(full, title, text) == kind
    assert _score("backend", title, text, full).content <= score.LISTING_CAP


@pytest.mark.parametrize(
    ("url", "title"),
    [
        ("/system-design/live-comments", "Design a live comments system"),
        ("/lld/case-studies/design-parking-lot-system", "Design a parking lot"),
        ("/en/blog/kafka", "How Kafka works"),
        ("/cs/caching", "Caching"),
        ("/clrs/chap06/6.1/", "6.1 Heaps"),
        ("/course/doc/create-a-cache", "Design a cache"),
        ("/blog/migrate-to-kafka", "Migrating to Kafka at scale"),
        ("/news/release-it", "Release It: stability patterns"),
    ],
)
def test_near_misses_stay(url: str, title: str) -> None:
    assert notlesson.why("https://example.org" + url, title, ENGLISH) == ""


def test_your_own_mark_beats_the_page_kind() -> None:
    url = "https://example.org/p/kafka/comments"
    g = gm.from_text("offer/backend", "", preset="backend")
    g.useful.append(url)
    row = {"url": url, "title": "Comments - Kafka", "text": "x", "kind": "page"}
    assert score.page([g], row)[g.name].content == 1.0


def test_meaning_cannot_lift_a_page_kind_over_the_cap() -> None:
    row = {"url": "https://example.org/p/kafka/comments", "title": "Comments - Kafka"}
    scores = {"g": score.Score(content=0.6)}
    score.cap_listing(row, scores)
    assert scores["g"].content == score.LISTING_CAP


# --- age ------------------------------------------------------------------


def test_an_idea_does_not_age_and_a_release_does() -> None:
    old = {"published": "2016-01-01", "today": dt.date(2026, 12, 28)}
    text = "Backpressure and load shedding keep tail latency low."
    idea = _score("high-scale", "Load shedding under overload", text, **old)
    news = _score("high-scale", "Announcing load shedding in v2.1", text, **old)
    assert idea.content - news.content > 0.15


def test_dated_titles_and_addresses() -> None:
    assert quality.dated("https://x.org/a", "What's new in Go 1.22")
    assert quality.dated("https://x.org/news/queue", "Queues")
    assert not quality.dated(
        "https://x.org/2019/queue", "Graceful behavior at capacity"
    )


# --- place, missing terms, short plurals ----------------------------------


def test_a_pages_place_counts_when_its_text_agrees() -> None:
    text = "Two heaps over a data structure; a sliding window; sort is slower."
    url = "https://example.org/leetcode/median"
    bare = {"heads": [], "kind": "page"}
    s = _score("dsa", "Find Median from Data Stream | LeetCode", text, url, **bare)
    assert s.content >= score.RELEVANT
    s = _score("dsa", "Find Median from Data Stream | LeetCode", "Median.", url, **bare)
    assert s.content < score.RELEVANT


def test_part_of_a_phrase_does_not_back_a_page() -> None:
    text = "We change the data. High level view. Batch processing, replication."
    s = _score("system-design", "Our plan", text, heads=["Change of data"])
    assert s.content < score.RELEVANT


def test_missing_terms_are_topics_now() -> None:
    assert _score("high-scale", "Hybrid Clock").content >= score.RELEVANT
    title = "Event-Driven Architectures - Queue vs Log"
    assert _score("system-design", title).content >= score.RELEVANT


def test_short_plurals_match_their_singular() -> None:
    assert terms.words("LLMs APIs GPUs") == ["llm", "api", "gpu"]
