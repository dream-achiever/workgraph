# SPDX-License-Identifier: Apache-2.0
"""Gaps the check of 2026-12-29 found (ADR-0077 §39): lessons hidden for a
vague word, a cut preview taken for a whole post, approved sites without a
verdict, one damaged score that stopped every verdict."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study.core import promo
from workgraph.agents.study.siteindex import (
    alive,
    pageaudit,
    score,
    sources,
    store,
    triage,
    verdicts,
)
from workgraph.agents.study.siteindex import goal as gm

PLAIN = "We wrote down each step that the team took and what came of it. "
THREE = "Sharding, replication and rate limiting came last. "
TOPICS = THREE + "Then load balancing, a message queue and consensus. "


def _score(preset: str, title: str, text: str, **more: Any) -> score.Score:
    g = gm.from_text(f"offer/{preset}", "", preset=preset)
    rest = gm.from_text("offer/system-design", "", preset="system-design")
    row = {
        "url": "https://example.org/guides/page",
        "title": title,
        "headings": [title],
        "text": text,
        "kind": "tutorial",
        **more,
    }
    return score.page([g, rest], row)[g.name]


def _text(word: str, times: int = 9, words: int = 2600, topics: str = TOPICS) -> str:
    # the subjects come late: the opening alone does not back the word
    return PLAIN * (words // 14) + f"{word} matters here. " * times + topics


# --- lessons about their title's vague word -------------------------------


@pytest.mark.parametrize(
    ("kind", "topics"),
    # a post with all six subjects counted before too: three show the change
    [("post", THREE), ("blog", THREE), ("tutorial", TOPICS), ("lesson", TOPICS)],
    ids=["post", "blog", "tutorial", "lesson"],
)
def test_a_long_lesson_about_its_vague_word_counts(kind: str, topics: str) -> None:
    text = _text("terraform", topics=topics)
    s = _score("devops", "Terraform modules", text, kind=kind)
    assert "vague word alone" not in s.why
    assert s.content >= score.RELEVANT


def test_a_post_needs_fewer_subjects_than_a_tutorial() -> None:
    text = _text("terraform", topics=THREE)
    post = _score("devops", "Terraform modules", text, kind="post")
    guide = _score("devops", "Terraform modules", text, kind="tutorial")
    assert post.content >= score.RELEVANT > guide.content


def test_an_ip_address_page_is_no_page_on_nat() -> None:
    s = _score("cs-fundamentals", "What is my IP address", PLAIN * 40)
    assert s.content < score.RELEVANT


@pytest.mark.parametrize(
    ("title", "text", "more"),
    [
        ("Terraform modules", _text("terraform", times=4), {}),
        ("Terraform modules", _text("terraform", words=300), {}),
        ("Terraform modules", _text("terraform", topics=""), {}),
        ("Terraform modules", _text("terraform"), {"kind": "page"}),
        ("Terraform modules", _text("terraform"), {"kind": "interview"}),
        (
            "Terraform modules",
            _text("terraform"),
            {"url": "https://docs.example.org/terraform/modules"},
        ),
        ("Announcing Terraform modules", _text("terraform"), {}),
        (
            "Terraform modules",
            _text("terraform"),
            {"url": "https://discuss.example.org/t/terraform-modules/12"},
        ),
        ("Our professional network", _text("network", topics=THREE), {"kind": "post"}),
    ],
    ids=[
        "seldom",
        "short",
        "no subject",
        "page",
        "interview",
        "manual",
        "news",
        "forum",
        "people",
    ],
)
def test_other_pages_with_a_vague_word_stay_out(
    title: str, text: str, more: dict[str, Any]
) -> None:
    assert _score("devops", title, text, **more).content < score.RELEVANT


@pytest.mark.parametrize(
    ("title", "want"),
    [
        ("Redis weekly update #7 - Full of keys - <ann>", "Redis: Full of keys"),
        ("Redis weekly update #7 - <ann>", "Redis weekly update #7"),
        ("Redis weekly update #7", "Redis weekly update #7"),
        ("How Kafka works | Site", "How Kafka works"),
    ],
)
def test_a_numbered_issue_is_named_by_its_subject(title: str, want: str) -> None:
    assert score.page_title(title, "https://example.org/news/7") == want


@pytest.mark.parametrize(
    ("preset", "title"),
    [
        ("inference", "Prompt caching explained"),
        ("cs-fundamentals", "Types of NAT"),
    ],
)
def test_missing_subjects_are_topics_now(preset: str, title: str) -> None:
    assert _score(preset, title, PLAIN * 40).content >= score.RELEVANT


# --- a cut members-only post ----------------------------------------------


def _member(words: int, minutes: int) -> str:
    return f"Member-only story\n\n{minutes} min read\n\n" + "word " * words


@pytest.mark.parametrize(
    ("words", "minutes", "cut"),
    [(232, 2, True), (400, 2, False), (180, 1, False), (900, 5, False)],
)
def test_a_cut_two_minute_post_is_a_preview(
    words: int, minutes: int, cut: bool
) -> None:
    assert bool(promo.preview_why(_member(words, minutes))) is cut


def test_the_scorer_and_the_audit_agree_on_a_cut_post() -> None:
    text = "Member-only story\n\n2 min read\n\n" + "consistent hashing " * 110
    assert pageaudit.walled(text)  # the audit: a wall
    s = _score("system-design", "Consistent hashing", text, kind="post")
    assert s.content == 0.0  # the scorer: no goal page, so I4 holds


# --- verdicts ---------------------------------------------------------------


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    return HubPaths(home=tmp_path)


def _approve(paths: HubPaths, *hosts: str) -> None:
    data = sources.load(paths)
    for h in hosts:
        data["discovered"][h] = {
            "host": h, "status": "approved", "value": 9,
            "anchors": ["consistent hashing"], "seeds": [f"https://{h}/learn/x"],
        }  # fmt: skip
    sources._save(paths, data)


def _index(paths: HubPaths, host: str, scores: list[Any]) -> None:
    with store.connect(paths, host) as con:
        for i, s in enumerate(scores):
            con.execute(
                "INSERT INTO pages (url, title, status, content) VALUES (?,?,'ok',?)",
                (f"https://{host}/a/{i}", f"Page {i}", s),
            )
        con.commit()


def test_an_approved_site_no_crawl_plans_has_a_reason(hub: HubPaths) -> None:
    _approve(hub, "docs.vllm.ai", "gone.example", "read.example", "docs.anthropic.com")
    alive.save(hub, {"gone.example": {"state": "dead", "detail": "no DNS answer"}})
    rows = {r["host"]: r for r in verdicts.build(hub)}
    assert rows["read.example"]["verdict"] == "keep"
    for host, word in (
        ("docs.vllm.ai", "engineering posts"),
        ("docs.anthropic.com", "engineering posts"),
        ("gone.example", "no DNS answer"),
    ):
        r = rows[host]
        assert (r["verdict"], r["decision"]) == ("not read", "keep")
        assert word in r["why"] and r["day"] and r["titles"]


def test_a_skipped_or_moved_site_gets_no_second_row(hub: HubPaths) -> None:
    from workgraph.agents.study.siteindex import signin

    _approve(hub, "skip.example", "old.example")
    signin.choose(hub, "skip.example", "skip")
    alive.save(
        hub, {"old.example": {"state": "moved", "to": "new.example", "final": "x"}}
    )
    rows = [r["host"] for r in verdicts.build(hub)]
    assert "skip.example" not in rows and len(rows) == len(set(rows))


def test_a_row_not_read_is_saved_shown_and_never_applied(hub: HubPaths) -> None:
    _approve(hub, "docs.vllm.ai")
    rows = verdicts.build(hub)
    saved = json.loads(verdicts.write(hub, rows).read_text())
    assert saved["docs.vllm.ai"]["verdict"] == "not read"
    assert "not read 1" in verdicts.render(rows)
    assert not [r for r in verdicts.named(rows, ["docs.vllm.ai"])
                if r["decision"] != "keep"]  # fmt: skip
    assert not triage.load(hub)["applied"]


@pytest.mark.parametrize("bad", ["notanumber", "nan", b"\x00\x01", None])
def test_one_damaged_score_does_not_stop_the_verdicts(hub: HubPaths, bad: Any) -> None:
    _approve(hub, "bad.example", "fine.example")
    _index(hub, "bad.example", [bad, 0.9, 0.1])
    _index(hub, "fine.example", [0.9, 0.8])
    rows = {r["host"]: r for r in verdicts.build(hub)}
    assert rows["bad.example"]["goal"] == 1 and rows["bad.example"]["read"] == 3
    assert rows["bad.example"]["titles"][0] == "Page 1"  # best first
    assert rows["fine.example"]["goal"] == 2
