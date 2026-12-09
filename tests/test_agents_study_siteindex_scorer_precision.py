# SPDX-License-Identifier: Apache-2.0
"""Page scorer precision fixes (2026-12-09): each case is a page the real
index counted as relevant that its owner marked not useful, plus the good
page of the same kind that must keep counting."""

from __future__ import annotations

from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_offtrack as offtrack
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_senses as senses
from workgraph.agents.study import siteindex_terms as terms


def _goal(preset: str) -> gm.Goal:
    return gm.from_text(f"offer/{preset}", "", preset=preset)


def _content(preset: str, title: str, heads: list[str], text: str = "") -> float:
    row = {
        "url": "https://example.org/post",
        "title": title,
        "headings": heads,
        "text": text,
        "kind": "post",
    }
    return score.page([_goal(preset)], row)[f"offer/{preset}"].content


def _topic(preset: str, label: str) -> dict:
    return next(t for t in _goal(preset).topics if t["label"].startswith(label))


# --- word senses ----------------------------------------------------------


def test_the_topic_word_itself_never_proves_its_own_meaning() -> None:
    t = _topic("system-design", "shard")
    assert "shard" not in t["with"]


def test_more_other_meaning_words_than_own_drops_the_match() -> None:
    t = _topic("system-design", "shard")
    fsdp = set(
        terms.words("PyTorch fully sharded data parallel: shard GPU training keys")
    )
    assert not senses.fits(t, fsdp)  # pytorch, gpu, train against one "key"
    db = set(terms.words("Sharding a database by hash of the key, array of shards"))
    assert senses.fits(t, db)


def test_the_whole_page_decides_a_bare_title() -> None:
    body = "The parking_lot crate gives Rust a faster mutex and lock."
    assert _content("system-design-cases", "Parking lot", [], body) < score.RELEVANT
    lld = "Design a parking lot: vehicles, spots, tickets and floors."
    assert _content("system-design-cases", "Parking lot", [], lld) >= score.RELEVANT


def test_thread_safety_articles_keep_counting() -> None:
    body = (
        "SimpleDateFormat is not thread safe. Two threads race; you get an "
        "exception or a wrong date. Fix it with synchronized, a lock or a "
        "thread pool with one formatter each: concurrency done right."
    )
    title = "SimpleDateFormat and Thread Safety in Java"
    assert _content("cs-fundamentals", title, [], body) >= score.RELEVANT
    bad = "Fix Exception in thread main java.lang.NoClassDefFoundError"
    assert (
        _content("cs-fundamentals", bad, [], "the error and its fix") < score.RELEVANT
    )


# --- vendor pages ---------------------------------------------------------


def test_vendor_reviews_and_buyer_guides_are_off_track() -> None:
    g = _goal("eng-blogs")
    for title in (
        "Rootly incident management review 2026: pros, cons, and honest assessment",
        "Postmortem software security: SOC 2, GDPR guide for SREs",
        "Best incident postmortem software for SRE teams in 2026",
        "Best Opsgenie alternatives for on-call teams",
        "incident.io pricing & migration costs",
    ):
        assert offtrack.penalty(g, title)[0] < 1.0, title


def test_study_pages_that_look_like_vendor_pages_stay() -> None:
    g = _goal("system-design-cases")
    for title in (
        "Design Parking Lot Pricing System",
        "LLM Fine Tuning: Best Practices & Tools",
        "Top 30 Microsoft Interview Questions for Software Development Engineer",
        "Alternative solutions for a Hive distributed cache",
        "Postmortem of the outage: timeline and root cause",
    ):
        assert offtrack.penalty(g, title) == (1.0, ""), title


def test_a_goal_about_compliance_keeps_compliance_pages() -> None:
    g = gm.from_text("sec", "security compliance, SOC 2, GDPR")
    assert offtrack.penalty(g, "SOC 2 and GDPR guide for SREs") == (1.0, "")


# --- listing headings -----------------------------------------------------


def test_headings_after_latest_posts_are_not_the_pages_own() -> None:
    heads = ["What happens if I break my bond?", "Latest posts", "LLM RAG prompts"]
    assert score.own_headings(heads) == heads[:1]
    assert score.own_headings(["A", "B"]) == ["A", "B"]


def test_a_blog_section_page_is_not_an_article() -> None:
    heads = ["Infrastructure", "Featured", "Caching at scale", "All Posts", "Kafka"]
    assert _content("backend", "Infrastructure - Dropbox", heads) < score.RELEVANT
