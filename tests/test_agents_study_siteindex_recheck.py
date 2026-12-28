# SPDX-License-Identifier: Apache-2.0
"""Rules of the 2026-12-28 recheck: a vague word needs a second sign, some
page kinds are never lessons, an idea does not age, a page's place counts."""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Any

import pytest

from workgraph.agents.study.siteindex import goal as gm
from workgraph.agents.study.siteindex import (
    notlesson,
    previews,
    quality,
    score,
    senses,
    terms,
)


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


# --- second round (RULES 11): faults found by reading pages ----------------


@pytest.mark.parametrize(
    ("url", "title"),
    [
        ("/uml/class-diagram", "Class Diagram"),
        ("/java/enum-of-arrays", "Enum of Arrays"),
        ("/design/rate-limiter", "Rate limiter (REST API)"),
        ("/locks/how-to-acquire-a-lock", "How to acquire a distributed lock"),
        ("/in/ur/blog/kafka", "How Kafka works"),
        ("/course-play/x/doc/12", "Monitoring, Drift, and Retraining"),
        ("/docs/tutorials/caching", "Use a cache in front of the database"),
        ("/lld/case-studies/whatsapp", "WhatsApp System Design"),
    ],
)
def test_lessons_the_first_rules_took_for_junk(url: str, title: str) -> None:
    assert notlesson.why("https://example.org" + url, title, ENGLISH) == ""


def test_big_o_is_not_portuguese() -> None:
    text = "Time O(n) space O(n) sort O(n log n) node E edge O(E) heap push pop " * 9
    assert not notlesson.foreign(text)


def test_a_language_with_accents_and_few_small_words_is_foreign() -> None:
    text = "Zelený zámeček chrání vaše heslo, protože zpráva šifrovaná putuje dál. "
    assert notlesson.foreign(text * 9)
    assert not notlesson.foreign(
        "The café résumé cache is what you need in the end. " * 9
    )


@pytest.mark.parametrize(
    "head",
    [
        "Continue Reading",
        "Keep reading",
        "Related Posts",
        "Related articles",
        "Recommended from Medium",
        "You may also like",
        "Read next",
        "Latest blog posts",
    ],
)
def test_cards_under_an_article_are_not_its_headings(head: str) -> None:
    heads = ["Props", head, "LLM agents with RAG"]
    assert score.own_headings(heads) == ["Props"]


@pytest.mark.parametrize(
    "head", ["Next steps", "Further reading", "See also", "Comments", "Related work"]
)
def test_headings_an_article_may_own_stay(head: str) -> None:
    assert score.own_headings(["Props", head, "Kafka"]) == ["Props", head, "Kafka"]


@pytest.mark.parametrize(
    ("preset", "stem", "vague"),
    [
        ("dsa", "sort", True),
        ("ai-engineer", "transformer", True),
        ("backend", "redi", True),
        ("backend", "performanc", True),
        ("backend", "kafka", False),
        ("backend", "postgresql", False),
        ("devops", "aws", False),
        ("cs-fundamentals", "http", False),
    ],
)
def test_vague_words_are_the_measured_ones(preset: str, stem: str, vague: bool) -> None:
    assert ((stem,) in senses.vague(preset)) is vague


def test_a_topic_with_the_same_word_does_not_back_it() -> None:
    text = "Connect your data and sync employees to the finance system."
    s = _score("fde", "HRIS integration", text)
    assert s.content < score.RELEVANT
    s = _score("dsa", "Prim's algorithm", "A graph with weighted edges.")
    assert s.content >= score.RELEVANT  # "graph algorithms" says more


def test_the_folder_backs_a_vague_word() -> None:
    text = "One homepage load asks for hundreds of keys."
    title = "What one homepage load asks of the cache"
    url = "https://example.org/learn/system-design/homepage-load"
    assert _score("system-design", title, text, url).content >= score.RELEVANT
    assert _score("system-design", title, text).content < score.RELEVANT


def test_a_practice_problem_names_its_subject_in_one_word() -> None:
    title = "Max chunks to make sorted"
    assert _score("dsa", title, "Array.", kind="problem").content >= score.RELEVANT
    assert _score("dsa", title, "Array.").content < score.RELEVANT


def test_a_lesson_in_a_course_names_its_subject_in_one_word() -> None:
    url = "https://example.org/courses/x/caching"
    s = _score("system-design", "Caching", "Text.", url, kind="lesson")
    assert s.content >= score.RELEVANT
    low = {"kind": "lesson", "meaning": {"offer/system-design": 0.3}}
    s = _score("system-design", "Caching", "Text.", url, **low)
    assert s.content < score.RELEVANT
    s = _score("system-design", "Caching", "Text.", url, kind="page")
    assert s.content < score.RELEVANT


def test_clear_topics_of_other_tracks_back_a_vague_word() -> None:
    goals = [
        gm.from_text(f"offer/{p}", "", preset=p) for p in ("devops", "system-design")
    ]
    row = {"url": "https://example.org/a", "title": "Monitoring", "kind": "post"}
    row["headings"] = ["Monitoring"]
    row["text"] = "Sharding, consistent hashing and load balancing in one system."
    assert score.page(goals, row)["offer/devops"].content >= score.RELEVANT
    row["text"] = "Watch your house."
    assert score.page(goals, row)["offer/devops"].content < score.RELEVANT


@pytest.mark.parametrize(
    ("preset", "title"),
    [
        ("inference", "Fast CUDA kernels"),
        ("inference", "Mixture of experts on one node"),
        ("backend", "Managing Elasticsearch at scale"),
        ("fde", "Software-defined data integration"),
        ("cs-fundamentals", "Page replacement"),
    ],
)
def test_more_missing_terms_are_topics_now(preset: str, title: str) -> None:
    assert _score(preset, title).content >= score.RELEVANT


def test_pytorch_needs_a_second_sign() -> None:
    text = "Fused kernels on one GPU raise tokens per second in LLM inference."
    assert _score("inference", "PyTorch in production", text).content >= 0.5
    assert _score("inference", "PyTorch day: schedule", "Join us.").content < 0.5


def test_the_similarity_kept_for_the_next_call_changes_no_score() -> None:
    from workgraph.agents.study.siteindex.semantic import Semantic

    g = gm.from_text("offer/backend", "", preset="backend")
    labels = {t["label"]: [1.0, float(i)] for i, t in enumerate(g.topics)}
    one, two = (Semantic("m", labels, (0.0, 1.0)) for _ in range(2))
    vec = [0.6, 0.8]
    one.meanings([g], vec)
    a = one.adjust([g], {g.name: score.Score(content=0.6)}, vec)
    b = two.adjust([g], {g.name: score.Score(content=0.6)}, vec)
    assert a[g.name].content == b[g.name].content
    other = one.adjust([g], {g.name: score.Score(content=0.6)}, [1.0, 0.0])
    fresh = two.adjust([g], {g.name: score.Score(content=0.6)}, [1.0, 0.0])
    assert other[g.name].content == fresh[g.name].content


# --- a product's own manual, a long paid preview (2026-12-28) ---------------


def _link(url: str, anchor: str = "") -> float:
    goals = [
        gm.from_text(f"offer/{p}", "", preset=p) for p in ("backend", "system-design")
    ]
    return score.link(goals, url, anchor or terms.slug_words(url)).best


V = "https://docs.example.org"


@pytest.mark.parametrize(
    ("url", "anchor"),
    [
        (f"{V}/guide/en/elasticsearch/reference/current/rollup-limits.html", ""),
        (f"{V}/en/driver/3.0/api/cassandra/column_container/", "ColumnContainer"),
        (f"{V}/doc/latest/cassandra/tools/index.html", ""),
    ],
)
def test_a_product_folder_says_nothing_about_its_page(url: str, anchor: str) -> None:
    assert _link(url, anchor) < score.QUEUE_MIN


@pytest.mark.parametrize(
    ("url", "anchor"),
    [
        (f"{V}/blog/elasticsearch-memory-usage", ""),
        (f"{V}/elasticsearch/", ""),
        (f"{V}/blog/cassandra/index.html", ""),
        (f"{V}/elasticsearch/p-1", "How Elasticsearch merges segments"),
        (f"{V}/cassandra/consistent-hashing", ""),
        (f"{V}/kafka/partitions", ""),  # other topics: a folder still counts
    ],
)
def test_a_link_that_names_its_subject_is_still_read(url: str, anchor: str) -> None:
    assert _link(url, anchor) >= score.RELEVANT


def _capped(text: str, why: str = "") -> score.Score:
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    s = score.Score(content=0.9, why=[why] if why else [])
    row = {"url": "https://example.org/p/x", "title": "LLMs", "text": text}
    previews.cap(con, row, {"g": s})
    con.close()
    return s


WALL = (
    "\n\n## This post is for paid subscribers\n\nSubscribe\n"
    "Already a paid subscriber? Sign in"
)


def test_a_long_preview_that_ends_at_a_paid_wall_is_no_goal_page() -> None:
    body = "Self-attention in detail. " * 1000
    s = _capped(body + WALL)
    assert s.content == 0.0 and s.why == [previews.WHY_PAID]
    assert _capped(body + WALL + "\n\nPreviousNext").content == 0.0


def test_a_whole_post_or_your_own_mark_stays() -> None:
    body = "Self-attention in detail. " * 1000
    assert _capped(body).content == 0.9
    assert _capped(body + WALL + "\n" + body).content == 0.9  # the wall mid-text
    assert _capped(body + WALL, "marked useful").content == 0.9
