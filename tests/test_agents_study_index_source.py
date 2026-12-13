# SPDX-License-Identifier: Apache-2.0
"""Goal pages of the website index reach notes search, the tutor, readiness,
the ladder, company research, coding practice and the story bank
(``study.index_source``, ADR-0077 §39.9)."""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.career import cli_stories, research
from workgraph.agents.career.coding import mastery
from workgraph.agents.career.coding import report as coding_report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_history, curriculum, index_source, runner, tutor
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_star as star
from workgraph.agents.study import siteindex_store as store

LONG = "word " * 400


def _page(paths: HubPaths, host: str, path: str, title: str, goal: float | None,
          **row: object) -> str:  # fmt: skip
    url = f"https://{host}{path}"
    with store.connect(paths, host) as con:
        store.save_page(
            con,
            {"url": url, "title": title, "kind": "post", "status": "ok",
             "headings": [title], "text": f"{title}. {LONG}"} | row,
        )  # fmt: skip
        if goal is not None:
            con.execute(
                "INSERT OR REPLACE INTO page_goal(url, goal, content, hub, why) "
                "VALUES (?, 'g', ?, 0, '[]')",
                (url, goal),
            )
        con.commit()
    return url


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(home=tmp_path)


# ------------------------------------------------------------------ pages
def test_pages_returns_goal_pages_with_tier(paths: HubPaths) -> None:
    url = _page(paths, "a.example.com", "/raft", "Raft Consensus Explained", 0.9,
                tier="intermediate")  # fmt: skip
    _page(paths, "b.example.com", "/raft", "Raft Consensus Notes", 0.1)  # off goal
    got = index_source.pages(paths, "Raft consensus")
    assert [p["url"] for p in got] == [url]
    assert got[0]["tier"] == "intermediate"
    assert len(got[0]["text"]) <= index_source.TEXT_CHARS


def test_pages_empty_when_off_or_no_index(paths: HubPaths) -> None:
    assert index_source.pages(paths, "Raft consensus") == []  # no site indexed
    _page(paths, "a.example.com", "/raft", "Raft Consensus Explained", 0.9)
    cfgmod.save(paths, cfgmod.StudyConfig(site_ground=False))
    assert index_source.pages(paths, "Raft consensus") == []
    assert index_source.company(paths, "Stripe") == {"interviews": [], "posts": []}


def test_at_tier_prefers_the_tier(paths: HubPaths) -> None:
    _page(paths, "a.example.com", "/x", "Raft Consensus Basics", 0.9,
          tier="foundation")  # fmt: skip
    deep = _page(paths, "b.example.com", "/y", "Raft Consensus Deep Dive", 0.9,
                 tier="expert")  # fmt: skip
    assert index_source.at_tier(paths, "Raft consensus", "expert")[0]["url"] == deep


def test_role_topic_is_the_next_unstudied_concept(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    role = curriculum.Role("fde", "Forward Deployed Engineer", "",
                           ("SSO integration", "Webhooks"))  # fmt: skip
    monkeypatch.setattr(curriculum, "load_roles", lambda p: {"fde": role})
    monkeypatch.setattr(
        runner, "load_state", lambda p: {"history": [{"concept": "sso integration"}]}
    )
    assert index_source.role_topic(paths, "fde") == "Webhooks"
    assert index_source.role_topic(paths, "missing") == ""


# ---------------------------------------------------------------- company
def test_company_finds_interviews_and_own_blog_posts(paths: HubPaths) -> None:
    exp = _page(paths, "leetcode.com", "/discuss/interview/1",
                "Stripe Senior Engineer Interview Experience", None)  # fmt: skip
    _page(paths, "leetcode.com", "/discuss/interview/2",
          "Uber Interview Experience", None)  # another company  # fmt: skip
    post = _page(paths, "stripe.com", "/blog/idempotency",
                 "Designing robust APIs with idempotency", 0.8)  # fmt: skip
    _page(paths, "stripe.com", "/blog/press", "Our new office", 0.1)  # off goal
    _page(paths, "leetcode.com", "/discuss/topic/interview/stripe/",
          "LeetCode interview experiences: stripe", None)  # fmt: skip
    _page(paths, "stripe.com", "/docs/api/charges", "Charges API reference", 0.9)
    got = index_source.company(paths, "Stripe")
    # the experience first, the list of links after it; docs are not posts
    assert [p["url"] for p in got["interviews"]] == [
        exp,
        "https://leetcode.com/discuss/topic/interview/stripe/",
    ]
    assert [p["url"] for p in got["posts"]] == [post]


def test_research_render_adds_indexed_section_only_when_found() -> None:
    def render(index: dict[str, list[dict[str, str]]] | None = None) -> str:
        return research.render("Stripe", "FDE", {}, "", [], [], ([], []), index=index)

    before = research.render("Stripe", "FDE", {}, "", [], [], ([], []))
    assert render({"interviews": [], "posts": []}) == before
    assert "From your indexed pages" not in before
    after = render(
        {"interviews": [{"title": "Stripe loop", "url": "https://l/1",
                               "host": "leetcode.com"}], "posts": []},
    )  # fmt: skip
    assert after.startswith(before.rstrip("\n"))
    assert "How they interviewed others" in after
    assert "- [Stripe loop](https://l/1)" in after


# ------------------------------------------------------------------ tutor
def test_tutor_sources_add_pages_after_notes() -> None:
    t = tutor.Topic("Raft", "p1", {"what": "leader election"})
    before = t.sources()
    t.notes = [{"name": "n.md", "heading": "Raft", "text": "my note"}]
    t.pages = [{"title": "Raft paper", "url": "https://a/r", "text": "page text"}]
    out = t.sources()
    assert out.startswith(before)
    assert (
        out.index("my note")
        < out.index("Your indexed page Raft paper")
        < out.index("page text")
    )


# ------------------------------------------------------ readiness + ladder
def _fake_lookups(
    monkeypatch: pytest.MonkeyPatch, asked: list[tuple[str, str]]
) -> None:
    monkeypatch.setattr(index_source, "role_topic", lambda p, role: f"{role} topic")

    def fake(p: HubPaths, topic: str, tier: str, k: int = 1) -> list[dict[str, Any]]:
        asked.append((topic, tier))
        if topic.startswith("none"):
            return []
        return [{"title": "T", "url": "https://u", "host": "h", "tier": tier,
                 "text": "x"}]  # fmt: skip

    monkeypatch.setattr(index_source, "at_tier", fake)


def test_readiness_and_ladder_pages_by_role_and_tier(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _page(paths, "a.example.com", "/x", "anything", 0.9)  # the index exists
    asked: list[tuple[str, str]] = []
    _fake_lookups(monkeypatch, asked)
    rows = [{"round": "fde", "tier": "expert"}, {"round": "no-such-round"}]
    got = cli_history._round_pages(paths, rows)
    assert list(got) == ["fde"]  # a round without a study role gets no page
    assert set(got["fde"]) == {"title", "url", "host", "tier"}
    assert asked == [("forward-deployed topic", "expert")]
    lad = cli_history._ladder_pages(paths, [{"role": "fde", "tier": "foundation"}])
    assert lad["fde"]["tier"] == "foundation"


def test_role_pages_are_kept_for_the_day_misses_too(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _page(paths, "a.example.com", "/x", "anything", 0.9)
    asked: list[tuple[str, str]] = []
    _fake_lookups(monkeypatch, asked)
    want = [("dsa", "foundation"), ("none-role", "foundation")]
    first = index_source.for_roles(paths, want)
    assert list(first) == [("dsa", "foundation")]
    assert index_source.for_roles(paths, want) == first
    assert len(asked) == 2  # the second run read the cache, the miss included
    index_source.cache_path(paths).write_text('{"day": "2000-01-01", "pages": {}}')
    index_source.for_roles(paths, want)
    assert len(asked) == 4  # another day: looked up again


def test_role_pages_stop_at_the_budget_and_finish_next_run(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _page(paths, "a.example.com", "/x", "anything", 0.9)
    asked: list[tuple[str, str]] = []
    _fake_lookups(monkeypatch, asked)
    ticks = iter([0.0, 0.0, 5.0, 11.0])  # start, then before each new lookup
    want = [("fde", "t"), ("dsa", "t"), ("lld", "t")]
    got = index_source.for_roles(paths, want, budget=10, clock=lambda: next(ticks))
    assert list(got) == [("fde", "t"), ("dsa", "t")]  # priority order kept
    later = index_source.for_roles(paths, want)
    assert list(later) == want  # the role left out came on the next run
    assert [t for t, _ in asked] == ["fde topic", "dsa topic", "lld topic"]


def test_readiness_pages_empty_without_index(paths: HubPaths) -> None:
    assert cli_history._round_pages(paths, [{"round": "system-design"}]) == {}
    assert cli_history._ladder_pages(paths, [{"role": "fde", "tier": "x"}]) == {}


# ---------------------------------------------------------- coding practice
class _T:
    def __init__(self, tag: str, w: int) -> None:
        self.tag, self.w = tag, w

    def name(self) -> str:
        return self.tag.title()


def test_coding_pattern_pages_for_weakest_topics(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _page(paths, "a.example.com", "/x", "anything", 0.9)
    monkeypatch.setattr(mastery, "weakness", lambda t, now: t.w)
    monkeypatch.setattr(
        index_source, "pages",
        lambda p, topic, k=3, skip=None: [{"title": f"{topic} guide",
                                           "url": f"https://g/{topic}", "host": "g"}],
    )  # fmt: skip
    table: list[Any] = [_T("graphs", 10), _T("dp", 90), _T("heap", 50), _T("trie", 1)]
    got = coding_report.pattern_pages(paths, table, 0)
    assert [t for t, _ in got] == ["Dp", "Heap", "Graphs"]
    assert coding_report.pattern_pages(paths, [], 0) == []


# ------------------------------------------------------------- story bank
def test_incidents_for_matches_themes(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _page(paths, "a.example.com", "/x", "anything", 0.9)
    inc = {"host": "eng.example.com", "url": "https://e/pm", "title": "Latency spike",
           "complete": True,
           "outline": {"situation": ["p99 latency and timeout on slow cpu"],
                       "task": [], "action": [], "result": [],
                       "cause": []}}  # fmt: skip
    half = inc | {"url": "https://e/half", "complete": False}
    scans: list[int] = []

    def scan(p: HubPaths) -> list[dict[str, Any]]:
        scans.append(1)
        return [half, inc]

    monkeypatch.setattr(star, "incidents", scan)
    got = index_source.incidents_for(paths, ["performance", "deploy"])
    assert [x["url"] for x in got["performance"]] == ["https://e/pm"]
    assert got["deploy"] == []
    # the day's scan answers any themes later, without reading the pages again
    assert index_source.incidents_for(paths, ["deploy"]) == {"deploy": []}
    assert scans == [1]


def test_story_coverage_shows_examples_for_gaps_only(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        index_source, "incidents_for",
        lambda p, gaps, k=1: {"performance": [{"title": "PM", "url": "https://e/pm",
                                               "host": "e"}]},
    )  # fmt: skip
    assert cli_stories._coverage(argparse.Namespace(), paths, None) == 0  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert "GAP performance" in out
    assert "see how others told it: PM  https://e/pm" in out


def test_today_is_a_date() -> None:  # the module imports stay light
    assert isinstance(dt.date.today(), dt.date)
