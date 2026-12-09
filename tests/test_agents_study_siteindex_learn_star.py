# SPDX-License-Identifier: Apache-2.0
"""Learned topics from marked pages and STAR outlines of incident pages
(2026-12-09): junk topics in the coverage report, marketing pages taken for
incidents, and real postmortems whose outline had no Result."""

from __future__ import annotations

from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_star as st


def _learned(preset: str, *titles: str) -> list[str]:
    g = gm.from_text("x", "", preset=preset)
    n = len(g.topics)
    for t in titles:
        g.learn(t)
    return [t["label"] for t in g.topics[n:]]


# --- fix 3: learned topics ------------------------------------------------


def test_title_filler_never_becomes_a_topic() -> None:
    got = _learned(
        "system-design", "DynamoDB Hot Partitions: Why They Happen and How to Fix Them"
    )
    assert "they happen" not in got and "fix them" not in got


def test_the_site_name_is_not_part_of_a_learned_topic() -> None:
    got = _learned("high-scale", "Consistent Hashing | Interview Cake")
    assert got == ["consistent hash"]


def test_a_phrase_that_only_narrows_an_existing_topic_is_not_added() -> None:
    assert _learned("system-design", "Consistent Hashing | Interview Cake") == []


def test_filler_words_are_trimmed_from_a_learned_phrase() -> None:
    got = _learned(
        "ai-engineer",
        "Create embeddings | OpenAI API",
        "LLM Evaluation: Metrics, Methods & Tools | PromptLayer",
    )
    assert "method tool" not in got and not any(x.startswith("creat") for x in got)


def test_marks_still_learn_from_useful_pages(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from workgraph.agents.context import HubPaths

    paths = HubPaths(home=tmp_path)
    gm.mark(paths, "https://e.org/a", "useful", "*", "Kafka exactly once semantics")
    g = gm.from_text("x", "", preset="backend")
    gm._feedback(paths, [g])
    assert "https://e.org/a" in g.useful
    assert any(t["label"].startswith("kafka exact once") for t in g.topics)


# --- fix 4: STAR outlines -------------------------------------------------

TEXT = "x" * 1300


def test_generic_incident_pages_are_not_incidents() -> None:
    heads = ["Incident management basics", "Timeline", "Root cause"]
    for title in (
        "Run incidents from Slack",
        "8 actionable tips to improve your incident management processes",
        "How much does incident response software cost for a 20-engineer team?",
        "Post-mortem software features: must-haves",
        "Postmortem Pitfalls",
    ):
        assert not st.is_incident(title, heads, TEXT), title


def test_a_title_naming_one_event_stays_an_incident() -> None:
    heads = ["What happened", "Timeline", "Root cause"]
    for title in (
        "2023-03-08 incident: A deep dive into our incident response",
        "The biggest-ever global outage: lessons for software engineers",
        "Handling a Regional Outage: Comparing the Response From AWS and GCP",
        "September 29 Outage Incident Report",
    ):
        assert st.is_incident(title, heads, TEXT), title


def test_curly_apostrophe_result_headings() -> None:
    assert st.part_of("What we\u2019re doing about it") == "result"
    assert st.part_of("Changes we\u2019re making") == "result"
    assert st.part_of("Where do we go from here?") == "result"
    assert st.part_of("1. Recap") == "situation"


PAGE = """Intro before the sections.

## What happened

Our token service became unavailable for twenty minutes on Monday morning.

## Timeline

At 14:02 we rolled back the deploy that changed the proxy cordoning rules.

## Lessons Learned

Monitoring quickly alerted us to a high rate of HTTP 500 errors
Rapidly distributed the fixed corpus to all clusters in every region
"""


def test_a_lessons_section_written_as_a_list_is_the_result() -> None:
    out = st.star(PAGE)
    assert out["result"][0].startswith("Monitoring quickly alerted")
    assert st.complete(out)


def test_no_result_section_takes_how_it_ended_from_the_text() -> None:
    text = (
        "## What happened\n\nThe API gateway rejected every request for an hour "
        "after a stale traffic rule was deployed.\n\n## Response\n\nWe rolled back "
        "the rule and drained the bad nodes from the pool quickly.\n\nService was "
        "fully restored at 14:32 UTC after the rollback finished.\n"
    )
    out = st.star(text)
    assert out["result"] == [
        "Service was fully restored at 14:32 UTC after the rollback finished."
    ]


def test_one_block_log_finds_what_was_done() -> None:
    text = (
        "The token service went down and broke verification for all machines.\n\n"
        "We restarted the token service on a new host and verification came back.\n"
    )
    out = st.star(text)
    assert out["action"] and out["action"][0].startswith("We restarted")


def test_an_apostrophe_leaves_no_one_letter_word() -> None:
    got = _learned("high-scale", "Why do we use the Linux kernel's TCP stack?")
    assert all(len(w) > 1 for x in got for w in x.split())
