# SPDX-License-Identifier: Apache-2.0
"""The index names the right page per topic and one site never stops a run
(2026-12-08 audit: 42 of 186 best pages were wrong, 155 runs failed)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_coverage as cov
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_run as run
from workgraph.agents.study import siteindex_senses as senses
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_terms as terms

HOST = "learn.example.org"
DAY = dt.date(2026, 12, 8)


def _topic(preset: str, text: str) -> dict:
    g = gm.Goal(name=f"offer/{preset}", source="test")
    g.add(text, 1.0, preset)
    return g.topics[0]


@pytest.mark.parametrize(
    ("preset", "topic", "wrong", "right"),
    [
        (
            "system-design",
            "caching",
            "CPU Cache Flushing Fallacy processor",
            "Caching with Redis: eviction and TTL",
        ),
        (
            "system-design-cases",
            "chat system",
            "A chat with Byron Cook podcast episode on automated reasoning systems",
            "Design a chat system with websockets and message delivery",
        ),
        (
            "system-design-cases",
            "parking lot",
            "parking_lot: Rust mutex crate",
            "Design a parking lot: vehicles, spots, tickets",
        ),
        (
            "system-design-cases",
            "leaderboard",
            "Chatbot Arena: what a LLM leaderboard score measures",
            "Design a game leaderboard with Redis sorted sets",
        ),
        (
            "dsa",
            "sorting",
            "Ordering vs sorting with Hibernate JPA",
            "Sorting algorithms: quicksort and mergesort complexity",
        ),
        (
            "cs-fundamentals",
            "threads",
            "Exception in thread main: fix the error",
            "Threads and the kernel scheduler",
        ),
        (
            "behavioral",
            "conflict resolution",
            ".NET assembly conflict resolution",
            "Conflict resolution with a colleague: a behavioral story",
        ),
        (
            "eng-blogs",
            "postmortem",
            "Postmortem guide for SOC 2 and GDPR audits",
            "Postmortem of the outage: timeline and root cause",
        ),
        (
            "high-scale",
            "event sourcing",
            "AWS Lambda event source via CloudFormation trigger",
            "Event sourcing: append to the event store and replay projections",
        ),
    ],
)
def test_the_other_meaning_does_not_count(
    preset: str, topic: str, wrong: str, right: str
) -> None:
    t = _topic(preset, topic)
    assert t.get("not"), f"{preset}/{topic} has no senses"
    assert not senses.fits(t, set(terms.words(wrong)))
    assert senses.fits(t, set(terms.words(right)))


def _page(con, url: str, title: str, heads: str, content: float, goal: str) -> None:  # type: ignore[no-untyped-def]
    con.execute(
        "INSERT INTO pages (url, title, headings, status, content) "
        "VALUES (?, ?, ?, 'ok', ?)",
        (url, title, heads, content),
    )
    con.execute(
        "INSERT INTO page_goal (url, goal, content, hub, why) VALUES (?,?,?,0,'')",
        (url, goal, content),
    )


def test_a_page_named_after_the_topic_beats_a_sidebar_list(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    g = gm.Goal(name="offer/dsa", source="test")
    g.add("heaps, two pointers, backtracking", 1.0, "dsa")
    with store.connect(paths, HOST) as con:
        # every DSA topic in its headings (a course sidebar), a higher score
        _page(con, f"https://{HOST}/two-pointer", "Two Pointer",
              "Two pointers Heaps Backtracking", 0.95, g.name)  # fmt: skip
        _page(con, f"https://{HOST}/heaps", "Heaps: a priority queue",
              "Heaps", 0.6, g.name)  # fmt: skip
        got = cov._about(con, [g])
    assert got[(g.name, "heap")][0][1].endswith("/heaps")
    assert got[(g.name, "two pointer")][0][1].endswith("/two-pointer")


def test_a_site_failure_is_logged_with_its_line_and_marked(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, HOST):
        pass
    s = {"host": HOST}
    seen: list[str] = []
    try:
        raise OSError(9, "Bad file descriptor")
    except OSError as exc:
        msg = run._site_error(paths, s, exc, DAY, seen.append)
    assert (
        "Bad file descriptor" in msg and "test_agents_study_siteindex_precision" in msg
    )
    assert "on to the next site" in seen[0]
    assert run._unreachable_today(paths, s, DAY)
    assert not run._unreachable_today(paths, s, DAY + dt.timedelta(days=1))


def test_unknown_site_is_not_unreachable(tmp_path: Path) -> None:
    assert not run._unreachable_today(HubPaths(tmp_path), {"host": "new.example"}, DAY)
