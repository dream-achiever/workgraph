# SPDX-License-Identifier: Apache-2.0
"""Goal pages of the website index reach the practice commands that did not
read it yet: distributed-systems labs (Gossip Glomers, MIT 6.5840), LLD katas,
LLD code review and interview debriefs (``study.index_source.topic_lines``).
Without an index each command prints exactly what it printed before."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.career import (
    cli_lab,
    cli_lld,
    cli_practice,
    debrief,
    kata,
    lld_solid,
)
from workgraph.agents.career import config as cfgmod
from workgraph.agents.career import lab_glomers as glomers
from workgraph.agents.career import lab_mit as mit
from workgraph.agents.career.cli_prep import _kata_check
from workgraph.agents.context import HubPaths
from workgraph.agents.study import index_source


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(home=tmp_path)


@pytest.fixture
def cfg() -> cfgmod.CareerConfig:
    return cfgmod.CareerConfig()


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


def _f(bucket: str, penalty: float) -> dict[str, Any]:
    return {"rule": "r", "bucket": bucket, "penalty": penalty}


# ---------------------------------------------------------------- helper
def test_topic_lines_empty_without_index_or_topics(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert index_source.topic_lines(paths, ["raft consensus"]) == []  # no index
    asked: list[str] = []
    _fake_pages(monkeypatch, asked)
    assert index_source.topic_lines(paths, []) == []
    assert asked == []  # no topic: no index read at all
    got = index_source.topic_lines(paths, ["raft consensus"])
    assert got == [index_source.READ_NEXT,
                   "  About raft consensus  https://e.example/raft"]  # fmt: skip
    head = index_source.topic_lines(paths, ["raft"], index_source.HEADING)
    assert head[0] == index_source.HEADING


# ---------------------------------------------------------------- topics
def test_glomers_topics_by_workload_then_title() -> None:
    assert glomers.read_topics(glomers.find("echo")) == []  # nothing to read
    ch = glomers.find("3c")
    assert glomers.read_topics(ch) == ["gossip protocol", "broadcast", ch.title]
    for c in glomers.CHALLENGES:  # every non-echo workload has topics
        assert c.workload == "echo" or glomers.read_topics(c)


def test_mit_topics_own_subject_first_and_no_repeat() -> None:
    assert mit.read_topics(mit.find("3a")) == [
        "Raft leader election", "raft consensus", "leader election"]  # fmt: skip
    assert mit.read_topics(mit.find("lock"))[0] == "distributed lock"
    assert mit.read_topics(mit.find("mr")) == ["MapReduce", "mapreduce"]
    for lab in mit.LABS:
        topics = mit.read_topics(lab)
        assert topics and len(topics) == len(set(topics))


def test_lld_topics_worst_bucket_first_hygiene_skipped() -> None:
    rep = {"findings": [_f("hygiene", 9), _f("O", 3), _f("S", 2), _f("S", 2),
                        _f("D", 2)]}  # fmt: skip
    b, top = lld_solid.BUCKET_TOPIC, lld_solid.SOLID_TOPIC  # overview last
    assert lld_solid.read_topics(rep) == [b["S"], b["O"], top]
    assert lld_solid.read_topics(rep, 1) == [b["S"], top]
    tie = {"findings": [_f("D", 2), _f("I", 2)]}  # tie: SOLID order
    assert lld_solid.read_topics(tie) == [b["I"], b["D"], top]
    cx = {"findings": [_f("complexity", 2)]}  # not a SOLID bucket: no overview
    assert lld_solid.read_topics(cx) == [b["complexity"]]
    assert lld_solid.read_topics({"findings": [_f("hygiene", 2)]}) == []
    assert lld_solid.read_topics({}) == []


def test_debrief_topics_weak_technical_questions_missing_first() -> None:
    row = {"questions": [
        {"kind": "design", "rating": 5, "missing": "", "general": "Design a feed"},
        {"kind": "behavioural", "rating": 1, "missing": "x", "general": "Conflict"},
        {"kind": "design", "rating": 3, "missing": "", "general": "Design a cache"},
        {"kind": "coding", "rating": 2, "missing": "sliding window",
         "general": "Longest substring"},
        {"kind": "design", "rating": 4, "missing": "quorum", "general": "Design KV"},
    ]}  # fmt: skip
    assert debrief.read_topics(row) == [
        "sliding window", "Longest substring", "Design a cache"]  # fmt: skip
    assert debrief.read_topics(row, 3)[-2:] == ["quorum", "Design KV"]
    assert debrief.read_topics({"questions": []}) == []


# ---------------------------------------------------------------- commands
def test_glomers_show_adds_pages_only_with_an_index(
    paths: HubPaths, cfg: cfgmod.CareerConfig, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    args = argparse.Namespace(lab_command="glomers", glomers_command="show",
                              challenge="3b")  # fmt: skip
    assert cli_lab.cmd_lab(args, paths, cfg) == 0
    before = capsys.readouterr().out
    assert before.strip() == glomers.spec_text(glomers.find("3b")).strip()
    _fake_pages(monkeypatch, [])
    assert cli_lab.cmd_lab(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert out.startswith(before)  # the spec unchanged, pages after it
    assert index_source.HEADING in out and "https://e.example/gossip" in out


def test_mit_failed_run_adds_read_next_pass_does_not(
    paths: HubPaths, cfg: cfgmod.CareerConfig, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    _fake_pages(monkeypatch, [])
    stub = argparse.Namespace(argv=["go", "test"], cwd=Path("/x"))
    monkeypatch.setattr(mit, "plan", lambda *a, **k: stub)
    monkeypatch.setattr(mit, "root_of", lambda p: Path("/x"))
    monkeypatch.setattr(mit, "record", lambda *a, **k: None)
    ok: list[bool] = [False]

    def run_once(p: Any, run: Any) -> Any:
        failed = [] if ok[0] else ["TestX"]
        return argparse.Namespace(ok=ok[0], seconds=1.0, failed=failed, tail=[])

    monkeypatch.setattr(mit, "run_once", run_once)
    args = argparse.Namespace(lab_command="mit", mit_command="run", lab="3a",
                              race=False, run="", repeat=1, explain=False)  # fmt: skip
    assert cli_lab.cmd_lab(args, paths, cfg) == 1
    out = capsys.readouterr().out
    assert index_source.READ_NEXT in out and "https://e.example/raft" in out
    ok[0] = True
    assert cli_lab.cmd_lab(args, paths, cfg) == 0
    assert index_source.READ_NEXT not in capsys.readouterr().out


def test_lld_review_adds_pages_for_the_worst_principle(
    paths: HubPaths, cfg: cfgmod.CareerConfig, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    rep = {"language": "python", "scores": {"overall": 7.0},
           "findings": [_f("O", 3)]}  # fmt: skip
    monkeypatch.setattr(cli_lld, "review", lambda *a, **k: (rep, []))
    monkeypatch.setattr(lld_solid, "table", lambda r: ["table"])
    args = argparse.Namespace(lld_command="review", path=str(paths.home),
                              include_tests=False, no_tools=True, no_model=True,
                              json=False)  # fmt: skip
    assert cli_lld._cmd(args, paths, cfg) == 0
    before = capsys.readouterr().out
    assert index_source.READ_NEXT not in before  # no index: as before
    asked: list[str] = []
    _fake_pages(monkeypatch, asked)
    assert cli_lld._cmd(args, paths, cfg) == 0
    assert asked[0] == lld_solid.BUCKET_TOPIC["O"]
    assert capsys.readouterr().out.startswith(before)
    args.json = True  # --json output stays pure JSON
    assert cli_lld._cmd(args, paths, cfg) == 0
    assert index_source.READ_NEXT not in capsys.readouterr().out


def test_kata_check_reads_the_kata_topic_after_the_check(
    paths: HubPaths, cfg: cfgmod.CareerConfig, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    meta = {"kata": "lru-cache", "title": "LRU cache", "minutes": 45,
            "started": "2026-12-17T10:00:00"}  # fmt: skip
    monkeypatch.setattr(kata, "read_meta", lambda f: meta)
    monkeypatch.setattr(kata, "pytest_missing", lambda: False)
    monkeypatch.setattr(kata, "run_tests",
                        lambda f: {"ok": True, "passed": 3, "total": 3})  # fmt: skip
    monkeypatch.setattr(kata, "static_review", lambda f: {"findings": [_f("S", 4)]})
    monkeypatch.setattr(lld_solid, "table", lambda r: ["table"])
    monkeypatch.setattr(kata, "record", lambda p, row: None)
    monkeypatch.setattr(kata, "result_row", lambda *a: {"id": "k1"})
    asked: list[str] = []
    _fake_pages(monkeypatch, asked)
    args = argparse.Namespace(dir=str(paths.home), no_judge=True)
    assert _kata_check(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert asked[:2] == ["LRU cache", lld_solid.BUCKET_TOPIC["S"]]
    assert out.index("saved kata check k1") < out.index(index_source.READ_NEXT)


def test_debrief_prints_pages_for_weak_questions(
    paths: HubPaths, cfg: cfgmod.CareerConfig, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip

    def args() -> argparse.Namespace:
        return argparse.Namespace(
            company="Acme", round_name="design", date="2026-12-17",
            question=["Design a rate limiter|2|token bucket"], outcome="pending",
            predicted=3, notes="", no_model=True)  # fmt: skip

    assert cli_practice._debrief(args(), paths, cfg) == 0
    assert index_source.READ_NEXT not in capsys.readouterr().out  # no index
    asked: list[str] = []
    _fake_pages(monkeypatch, asked)
    assert cli_practice._debrief(args(), paths, cfg) == 0
    out = capsys.readouterr().out
    assert asked[0] == "token bucket"
    assert index_source.READ_NEXT in out and "https://e.example/token" in out
