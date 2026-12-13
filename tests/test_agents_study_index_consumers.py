# SPDX-License-Identifier: Apache-2.0
"""Goal pages of the website index reach pack refresh, mock rounds, the FDE
simulator, estimate, coding drill and explain, and story drafting
(``study.index_source``, ADR-0077 §39.9). Without an index every feature
prints and stores what it did before."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.career import cli_prep, cli_stories, estimate, fde_sim, mock
from workgraph.agents.career.coding import explain
from workgraph.agents.career.coding import report as coding_report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import index_source, news
from workgraph.agents.study import siteindex_store as store

NOW = dt.datetime(2026, 12, 13, 10, 0)
LONG = "word " * 400
CONCEPT = "Webhooks, polling and event-driven integration"


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(home=tmp_path)


def _page(paths: HubPaths, host: str, path: str, title: str) -> str:
    url = f"https://{host}{path}"
    with store.connect(paths, host) as con:
        store.save_page(
            con,
            {"url": url, "title": title, "kind": "post", "status": "ok",
             "headings": [title], "text": f"{title}. {LONG}"},
        )  # fmt: skip
        con.execute(
            "INSERT OR REPLACE INTO page_goal(url, goal, content, hub, why) "
            "VALUES (?, 'g', 0.9, 0, '[]')",
            (url,),
        )
        con.commit()
    return url


def _fake_pages(monkeypatch: pytest.MonkeyPatch, asked: list[str]) -> None:
    def pages(
        p: HubPaths, topic: str, k: int = 3, skip: set[str] | None = None,
        chars: int = 1500,
    ) -> list[dict[str, Any]]:  # fmt: skip
        asked.append(topic)
        url = f"https://e.example/{topic.split()[0].lower()}"
        if url in (skip or set()):
            return []
        return [{"url": url, "title": f"About {topic}", "host": "e.example",
                 "goal": 0.9, "tier": "", "text": "t"}][:k]  # fmt: skip

    monkeypatch.setattr(index_source, "pages", pages)


# ---------------------------------------------------------------- helpers
def test_for_topics_first_topic_first_and_no_page_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    _fake_pages(monkeypatch, asked)
    got = index_source.for_topics(
        HubPaths(home=Path("/x")), ["Raft one", "Raft two", "Paxos", "Gossip"], 2
    )
    # "Raft two" maps to the same URL as "Raft one": skipped, not repeated
    assert [p["url"] for p in got] == ["https://e.example/raft",
                                       "https://e.example/paxos"]  # fmt: skip
    assert asked == ["Raft one", "Raft two", "Paxos"]  # stops at k


def test_block_is_empty_without_pages() -> None:
    assert index_source.block([]) == []
    page = {"title": "T", "url": "https://e/t", "tier": "expert"}
    assert index_source.block([page], "H:") == ["H:", "  T [expert]  https://e/t"]


# ---------------------------------------------------------------- mock rounds
def _session() -> mock.Session:
    q = mock.Question("Design X", "given")
    s = mock.Session("design", "senior", "backend", q, 5)
    s.turns = [{"who": "interviewer", "text": "Design X"},
               {"who": "candidate", "text": "a cache"}]  # fmt: skip
    return s


def test_mock_save_keeps_pages_only_when_given(paths: HubPaths) -> None:
    row = mock.save(paths, _session(), [], [], "", NOW)
    assert "pages" not in row  # before: the same row
    row = mock.save(paths, _session(), [], [], "", NOW, ["https://e/x"])
    assert row["pages"] == ["https://e/x"]
    assert mock.history(paths)[-1]["pages"] == ["https://e/x"]


# ---------------------------------------------------------------- FDE simulator
def test_fde_read_topics_put_what_you_missed_first() -> None:
    sc = fde_sim.scenarios()["partner-api"]
    cov = {"requirements": {"missed": ["idempotency", "timing", "rate-limit"]},
           "data_issues": {"missed": ["dup"]}}  # fmt: skip
    assert fde_sim.read_topics(sc, cov) == [
        fde_sim.READ_TOPICS["idempotency"],  # rate-limit has the same topic: once
        fde_sim.DISCOVERY,  # a requirement without its own topic
        fde_sim.MESSY_DATA,
        sc.title,
    ]
    none: dict[str, Any] = {
        "requirements": {"missed": []},
        "data_issues": {"missed": []},
    }
    assert fde_sim.read_topics(sc, none) == [sc.title]


# ---------------------------------------------------------------- estimate
def test_estimate_prints_pages_after_the_numbers(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_prep._estimate_pages(paths)
    assert capsys.readouterr().out == ""  # no index: nothing new
    asked: list[str] = []
    _fake_pages(monkeypatch, asked)
    cli_prep._estimate_pages(paths)
    out = capsys.readouterr().out
    assert asked[0] == estimate.READ_TOPICS[0]
    assert index_source.HEADING in out
    assert "https://e.example/back-of-the-envelope" in out


# ---------------------------------------------------------------- coding
def test_problem_page_uses_the_most_asked_core_tag(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert coding_report.problem_page(paths, ["array", "hash-table"]) is None
    asked: list[str] = []
    _fake_pages(monkeypatch, asked)
    got = coding_report.problem_page(paths, ["not-a-core-tag", "math", "array"])
    assert got is not None and got[0] == "Array"  # weight 1 beats math's 0.4
    assert asked == ["Array"]


def _note(**extra: Any) -> dict[str, Any]:
    return {"question": "Q?", "lesson": "L", "answer": "A", "title": "Two Sum",
            "url": "https://leetcode.com/problems/two-sum/", "verdict": "WA",
            "why_failed": "W", "fix": "F", "day": "2026-12-13",
            "n": 1} | extra  # fmt: skip


def test_explain_note_shows_its_page_only_when_it_has_one() -> None:
    plain = _note()
    assert "Read:" not in explain.card(plain)["answer_md"]
    assert not any("Read:" in x for x in explain.markdown({"k": plain}))
    read = {"topic": "Array", "title": "Arrays", "url": "https://e/arrays"}
    noted = _note(read=read)
    assert (
        "**Read:** [Arrays](https://e/arrays) (Array)"
        in explain.card(noted)["answer_md"]
    )
    lines = explain.markdown({"k": noted})
    assert lines[-1] == "  Read: [Arrays](https://e/arrays) (Array)"
    assert lines[-2].endswith("  ")  # a Markdown line break before it


def test_explain_report_page_from_catalog_tags(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert explain.report_page(paths, {"tags": ["array"]}) is None
    _fake_pages(monkeypatch, [])
    got = explain.report_page(paths, {"tags": ["array"]})
    assert got == {"topic": "Array", "title": "About Array",
                   "url": "https://e.example/array"}  # fmt: skip


# ---------------------------------------------------------------- stories
def test_story_draft_examples_dedup_and_cap(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    same = {"title": "PM", "url": "https://e/pm", "host": "e"}
    other = {"title": "PM2", "url": "https://e/pm2", "host": "e"}
    monkeypatch.setattr(
        index_source, "incidents_for",
        lambda p, themes, k=1: {"a": [same], "b": [same, other], "c": [other]},
    )  # fmt: skip
    assert cli_stories._told(paths, ["a", "b", "c"]) == [same, other]
    assert cli_stories._told(paths, []) == []


# ---------------------------------------------------------------- pack refresh
def _pack(packs: Path, name: str, **extra: Any) -> Path:
    d = packs / name
    d.mkdir(parents=True)
    q = {"q": "How?", "answer_md": "Like this.", "check": {"status": "verified"}}
    pack = {"concept": CONCEPT, "role": "forward-deployed", "questions": [q]} | extra
    (d / "pack.json").write_text(json.dumps(pack))
    return d


def _load(d: Path) -> dict[str, Any]:
    return dict(json.loads((d / "pack.json").read_text()))


def test_refresh_index_makes_a_goal_page_the_packs_news(
    paths: HubPaths, tmp_path: Path
) -> None:
    url = _page(paths, "a.example.com", "/wh", "Webhooks and polling for integration")
    packs = tmp_path / "packs"
    d = _pack(packs, "2026-12-01-webhooks")
    cfg = cfgmod.StudyConfig()
    assert news.refresh_index(paths, cfg, packs, NOW, lambda m: None) == [d.name]
    pack = _load(d)
    assert [e["url"] for e in pack["evidence"]] == [url]
    assert pack["evidence"][0]["index"] is True
    mark = pack["questions"][0]["news"]
    assert mark["status"] == "open" and mark["index"] is True
    assert "goal page of your website index" in news.claim(pack["questions"][0])
    # once a study day
    assert news.refresh_index(paths, cfg, packs, NOW, lambda m: None) == []


@pytest.mark.parametrize("case", ["open mark", "page used", "full"])
def test_refresh_index_leaves_open_marks_used_pages_and_full_packs(
    paths: HubPaths, tmp_path: Path, case: str
) -> None:
    url = _page(paths, "a.example.com", "/wh", "Webhooks and polling for integration")
    packs = tmp_path / "packs"
    cases: dict[str, dict[str, Any]] = {
        "open mark": {"questions": [{"q": "How?", "answer_md": "A",
                                     "news": {"status": "open"}}]},
        "page used": {"sources": [{"url": url}]},
        "full": {"evidence": [{"url": f"https://x/{i}", "index": True}
                              for i in range(news.INDEX_MAX)]},
    }  # fmt: skip
    d = _pack(packs, "2026-12-01-webhooks", **cases[case])
    before = _load(d)
    assert news.refresh_index(paths, cfgmod.StudyConfig(), packs, NOW, print) == []
    assert _load(d) == before


def test_refresh_index_off_without_index_or_site_ground(
    paths: HubPaths, tmp_path: Path
) -> None:
    packs = tmp_path / "packs"
    _pack(packs, "2026-12-01-webhooks")
    assert news.refresh_index(paths, cfgmod.StudyConfig(), packs, NOW, print) == []
    assert "evidence" not in _load(packs / "2026-12-01-webhooks")


def test_feed_news_claim_is_unchanged() -> None:
    q = {"news": {"status": "open", "title": "T", "date": "2026-12-01"}}
    assert news.claim(q).startswith('A source newer than this answer, "T"')
