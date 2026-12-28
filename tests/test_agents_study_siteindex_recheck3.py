# SPDX-License-Identifier: Apache-2.0
"""Rules 13 (2026-12-28): a long post about its title's vague word counts, a
command's or a setting's own manual page does not, a thread may acquire a
lock, and a few subjects that had no topic of their own have one."""

from __future__ import annotations

from typing import Any

import pytest

from workgraph.agents.study.siteindex import goal as gm
from workgraph.agents.study.siteindex import notlesson, score
from workgraph.agents.study.siteindex.extract import own_title

ENGLISH = "This is how the cache works and why you need it when the load grows. " * 9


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
    # the other tracks' clear topics are the second sign, as in a real run
    rest = [gm.from_text(f"offer/{p}", "", preset=p) for p in ("system-design",)]
    return score.page([g, *rest], row)[g.name]


# --- a long post about its title's vague word -----------------------------

PLAIN = "We measured it again and wrote down each step that the team took. "
TOPICS = (
    "Sharding, replication, a message queue, rate limiting and consensus. "
    "Load balancing came last. "
)


def _post(word: str, times: int = 8, words: int = 1500, topics: str = TOPICS) -> str:
    # the subjects come late: the opening alone does not back the word
    body = PLAIN * (words // 13)
    return body + f" {word} matters here. " * times + topics


@pytest.mark.parametrize(
    ("preset", "word", "title"),
    [
        ("backend", "performance", "Reflections on software performance"),
        ("eng-blogs", "migration", "How we rolled out a very large migration"),
        ("devops", "monitoring", "Monitoring tiny web services"),
    ],
)
def test_a_long_post_about_its_vague_word_counts(
    preset: str, word: str, title: str
) -> None:
    s = _score(preset, title, _post(word))
    assert s.content >= score.RELEVANT
    assert "vague word alone" not in s.why


@pytest.mark.parametrize(
    ("why", "title", "text", "more"),
    [
        ("short", "Reflections on performance", _post("performance", 8, 300), {}),
        ("named once", "Reflections on performance", _post("performance", 1), {}),
        (
            "no other subject",
            "Reflections on performance",
            _post("performance", topics=""),
            {},
        ),
        (
            "a manual, not a post",
            "Performance",
            _post("performance"),
            {"kind": "docs"},
        ),
        ("news", "Announcing performance in v2.1", _post("performance"), {}),
        ("phones", "Performance in your iOS app", _post("performance"), {}),
        (
            "the site's own product",
            "Performance dashboards in Acme",
            _post("performance"),
            {"url": "https://www.acme.com/blog/dashboards"},
        ),
    ],
)
def test_other_pages_with_a_vague_word_stay_out(
    why: str, title: str, text: str, more: dict[str, Any]
) -> None:
    s = _score("backend", title, text, **more)
    assert "vague word alone" in s.why, why
    assert s.content < score.RELEVANT, why


@pytest.mark.parametrize(
    ("url", "title", "own"),
    [
        ("https://www.acme.com/blog/x", "Dashboards in Acme", True),
        ("https://www.acme.com/blog/x", "How Acme cut its latency", False),
        ("https://eng.acme.com/x", "Mobile latency at Acme", False),
        ("https://acme.engineering/x", "Acme performance tests", False),
        ("https://www.acme.com/blog/x", "Dashboards for all", False),
        ("not an address", "Acme", False),
    ],
)
def test_a_post_named_after_the_sites_product(url: str, title: str, own: bool) -> None:
    assert score._own_product(url, title) is own


def test_a_post_on_neural_networks_is_not_backed_as_networking() -> None:
    title = "Reflections on neural network training"
    s = _score("devops", title, _post("network"))
    assert "vague word alone" in s.why


# --- the site's name written first ----------------------------------------


@pytest.mark.parametrize(
    ("title", "url", "want"),
    [
        ("Acme | How does a CDN work?", "https://acme.com/x", "How does a CDN work?"),
        ("Acme - Caching | Guides", "https://www.acme.com/x", "Caching"),
        ("Big Acme | Kafka", "https://blog.bigacme.io/x", "Kafka"),
        ("acme.dev | Kafka", "https://acme.dev/x", "Kafka"),
        # the page's own part comes first, or there is nothing else
        ("Kafka | Acme", "https://acme.com/x", "Kafka"),
        ("Acme", "https://acme.com/", "Acme"),
        ("Acme | ", "https://acme.com/", "Acme"),
        ("A | B", "", "A"),
        ("", "https://acme.com/", ""),
    ],
)
def test_the_sites_name_is_not_the_title(title: str, url: str, want: str) -> None:
    assert score.page_title(title, url) == want
    assert score.page_title(title) == own_title(title)


def test_a_guide_is_scored_by_its_own_title() -> None:
    title, url = "Acme | How to scale a message queue", "https://acme.com/guides/x"
    s = _score("system-design", title, "Steps.", url, heads=[], kind="page")
    assert s.content >= score.RELEVANT


# --- looked up, not learned from ------------------------------------------

COMMAND = (
    "Creates a cluster. Kafka topics follow. Usage tool cluster create\nUsage\n"
    "tool cluster create <name>\nFlags\n--name string\n--region string\n--size int\n"
)


@pytest.mark.parametrize(
    ("url", "title", "text"),
    [
        ("/reference/tool/cluster/create/", "tool cluster create", COMMAND),
        ("/docs/cli/webhook/", "webhook", ""),
        ("/commands/x", "tool admin shards Command Reference", ""),
        ("/plugins/kafka-log/reference/", "Kafka Log", ""),
        ("/manual/config.html", "Server Configuration Parameter Reference", ""),
        ("/docs/manual/mapreduce/", "mapReduce (database command)", ""),
        ("/api/pkg.thread.html", "pkg.thread", ""),
        ("/_autosummary/pkg.lax.html", "pkg.lax", ""),
        ("/docs/v1/api/http/set-props/", "HTTP Set Properties", ""),
    ],
)
def test_a_command_or_settings_page_is_no_lesson(
    url: str, title: str, text: str
) -> None:
    full = "https://docs.example.org" + url
    assert notlesson.why(full, title, text) == "command or settings reference"
    assert _score("backend", title, text, full).content <= score.LISTING_CAP


@pytest.mark.parametrize(
    ("url", "title", "text"),
    [
        # lessons a manual keeps under /reference/
        ("/framework/reference/web/webflux-websocket.html", "WebSockets", ENGLISH),
        ("/learn/caching/quick-reference", "Caching Quick Reference", ENGLISH),
        ("/tutorial/osi", "OSI Reference Model", ENGLISH),
        ("/docs/reference-architectures/", "Multi-Cluster Reference Architecture", ""),
        ("/blog/node", "node.js Flame Graphs on Linux", ENGLISH),
        ("/blog/api-outage", "api.example.com outage", ENGLISH),
        ("/design-patterns/command/go/example", "Command in Go", ENGLISH),
        ("/blog/api/rest/design", "Designing REST APIs", ENGLISH),
        # a lesson that shows flags has no list of them
        ("/docs/serving", "PD Disaggregation", "Usage\n--a-b --c-d --e-f " + ENGLISH),
    ],
)
def test_lessons_near_a_reference_stay(url: str, title: str, text: str) -> None:
    assert notlesson.why("https://docs.example.org" + url, title, text) == ""


def test_an_old_release_manual_is_no_lesson() -> None:
    url = "https://docs.example.org/framework/docs/4.3.12.RELEASE/cache.html"
    assert notlesson.why(url, "Cache") == "manual of one old version"


# --- acquires -------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "What happens when a thread acquires a mutex",
        "How a Node Acquires Leadership in Raft",
        "Waiting to acquire a distributed lock",
        "Goroutine Acquires Mutex Then Panics",
        "Transaction Acquires Row Locks",
    ],
)
def test_a_thread_may_acquire_a_lock(title: str) -> None:
    assert notlesson.why("https://example.org/blog/x", title, ENGLISH) == ""


@pytest.mark.parametrize(
    "title",
    [
        "Acme acquires Widget, maker of widgets",
        "Acme Cloud Acquires Widget",
        "Letter from the CEO: Acme acquires Widget",
        "Acme to Acquire Widget",
        "Acme joins forces with Widget",
    ],
)
def test_company_news_stays_out(title: str) -> None:
    why = notlesson.why("https://example.org/blog/x", title, ENGLISH)
    assert why == "notice, not a lesson"


# --- subjects that had no topic -------------------------------------------


@pytest.mark.parametrize(
    ("preset", "title"),
    [
        ("system-design", "How does a CDN work?"),
        ("system-design", "WebSockets vs long polling"),
        ("system-design", "Service mesh"),
        ("system-design", "Connection pooling"),
        ("high-scale", "Off-CPU flame graphs"),
        ("cs-fundamentals", "Three kinds of memory leaks"),
    ],
)
def test_missing_subjects_are_topics_now(preset: str, title: str) -> None:
    assert _score(preset, title).content >= score.RELEVANT
