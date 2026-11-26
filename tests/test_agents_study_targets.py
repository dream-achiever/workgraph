# SPDX-License-Identifier: Apache-2.0
"""Interview targets, the day plan, readiness per round (ADR-0077 §34), the
browser-opened problems in career coding, and the new mock kinds."""

from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import mock, pipeline
from workgraph.agents.career.coding import mastery
from workgraph.agents.career.coding.mistakes import Problem
from workgraph.agents.study import curriculum, history, readiness, srs, targets

TODAY = dt.date(2026, 11, 26)
KNOWN = {"backend-senior", "dsa", "forward-deployed", "scenario", "bar-raiser", "lld"}


def test_add_validates_and_guesses_rounds(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    t = targets.add(paths, "Acme", "Senior Forward Deployed Engineer", "2026-12-08")
    assert t.rounds == ["dsa", "fde", "scenario", "behavioural"]
    with pytest.raises(ValueError, match="unknown round"):
        targets.add(paths, "X", rounds=["dsa", "nope"])
    with pytest.raises(ValueError):
        targets.add(paths, "X", date="next week")
    targets.add(paths, "acme", "SWE", rounds=["dsa"])  # same company: replaced
    assert [x.rounds for x in targets.manual(paths)] == [["dsa"]]
    assert targets.remove(paths, "ACME") and not targets.manual(paths)


def test_active_target_soonest_dated_then_undated(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    targets.add(paths, "Later", "SWE", "2026-12-30")
    targets.add(paths, "Soon", "SWE", "2026-12-02")
    targets.add(paths, "Past", "SWE", "2026-11-01")
    assert targets.active(paths, TODAY).company == "Soon"
    assert targets.active(paths, dt.date(2027, 2, 1)) is None  # all dated ones gone
    targets.add(paths, "Open", "SWE")
    assert targets.active(paths, dt.date(2027, 2, 1)).company == "Open"


def test_pipeline_and_history_targets(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    pipeline.add(
        paths, title="AI Engineer", company="Beta", stage="loop", due="2026-12-01"
    )
    data = history.load(paths)
    data["pages"]["job:lever:gamma:1"] = {
        "kind": "job",
        "company": "Gamma",
        "role": "Forward Deployed Engineer",
        "url": "https://jobs.lever.co/gamma/1",
        "applied": True,
        "last": "2026-11-20",
    }
    data["pages"]["job:lever:delta:1"] = {
        "kind": "job",
        "company": "Delta",
        "role": "SWE",
        "url": "https://jobs.lever.co/delta/1",
        "last": "2026-11-20",
    }  # only viewed, never applied
    history.save(paths, data)
    rows = {t.company: t for t in targets.all_targets(paths)}
    assert set(rows) == {"Beta", "Gamma"}
    assert rows["Beta"].source == "pipeline" and "ai" in rows["Beta"].rounds
    assert rows["Gamma"].source == "history" and "fde" in rows["Gamma"].rounds
    assert (
        targets.active(paths, TODAY).company == "Beta"
    )  # history is a suggestion only


def test_target_roles_come_first_until_the_date(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    cfg_roles = ["backend-senior", "forward-deployed"]
    assert targets.order_and_priority(paths, cfg_roles, [], KNOWN, TODAY) == (
        cfg_roles,
        [],
    )
    targets.add(paths, "Acme", rounds=["dsa", "scenario"], date="2026-12-08")
    order, prio = targets.order_and_priority(
        paths, cfg_roles, ["forward-deployed"], KNOWN, TODAY
    )
    assert order == [*cfg_roles, "dsa", "scenario"]
    assert prio == ["dsa", "scenario", "forward-deployed"]
    roles = curriculum.load_roles(paths)
    hist: list[dict[str, str]] = []
    for _ in range(4):
        p = curriculum.next_concept(roles, order, hist, priority=prio)
        hist.append({"concept": p.concept, "role": p.role.id})
    assert sum(h["role"] in prio for h in hist) >= 2


def test_plan_rotates_mocks_and_tapers(tmp_path: Path) -> None:
    t = targets.Target("Acme", "FDE", "2026-12-01", ["dsa", "fde", "behavioural"])
    rows = targets.plan(t, TODAY, days=30)
    assert len(rows) == 5  # up to the day before the interview
    assert all("DSA" in r["practice"][0] for r in rows)
    assert "career mock fde" in " ".join(rows[0]["practice"])
    assert rows[-1]["focus"] == rows[-2]["focus"] == "review only"
    assert (
        targets.plan(targets.Target("X", rounds=["lld"]), TODAY, days=3)[0]["focus"]
        == "lld"
    )


def test_readiness_levels_from_answers_and_mocks(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    assert readiness.level(None, None, None) == "no evidence"
    assert readiness.level(0.7, 8, 7.5) == "ready"
    assert readiness.level(0.1, 6, None) == "close"
    assert readiness.level(0.1, 3, 4) == "gap"
    data = srs.load(paths)
    srs.add_pack(data, "deck:history-reads", 2, TODAY)
    data["items"]["deck:history-reads#1"]["box"] = 3
    srs.save(paths, data)
    log = tmp_path / ".agents/career/mocks.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(
        json.dumps({"kind": "fde", "at": "2026-11-25T10:00:00", "overall": 8.0}) + "\n"
    )
    row = readiness.rows(paths, ["fde"], TODAY)[0]
    assert (
        row["level"] == "close"
        and "1/2 known" in row["why"]
        and "mocks 8.0" in row["why"]
    )
    dsa = readiness.rows(paths, ["dsa"], TODAY)[0]
    assert dsa["level"] == "no evidence" and "coding sync" in dsa["next"]


def test_recommend_adds_browser_opened_problems_not_solved() -> None:
    probs = {
        "leetcode:two-sum": Problem(
            "leetcode:two-sum",
            "leetcode",
            "two-sum",
            "Two Sum",
            [{"id": "1", "status": "AC", "ts": 1}],
        )
    }
    catalog = {
        "leetcode:lru-cache": {"title": "LRU Cache", "difficulty": "Medium"},
        "leetcode:jump-game": {"title": "Jump Game", "status": "ac"},
    }
    table = mastery.topics(probs, catalog, 10**9)
    opened = {
        "leetcode:two-sum": "2026-11-20",
        "leetcode:lru-cache": "2026-11-22",
        "leetcode:jump-game": "2026-11-23",
    }
    fin = mastery.recommend(probs, catalog, table, 10**9, opened=opened)["finish"]
    assert [p.key for p in fin] == ["leetcode:lru-cache"]
    assert "opened in your browser 2026-11-22" in fin[0].why
    assert mastery.recommend(probs, catalog, table, 10**9)["finish"] == []


@pytest.mark.parametrize("kind", ["lld", "ai", "fde", "scenario"])
def test_new_mock_kinds_have_rubrics_and_questions(tmp_path: Path, kind: str) -> None:
    r = mock.load_rubric(None, kind)
    assert len(r.lines) >= 4 and len(r.pushbacks) >= mock.MIN_PUSHBACKS[kind]
    q = mock.pick_question(
        HubPaths(tmp_path), kind, "backend-senior", r, TODAY, random.Random(0)
    )
    assert q.text and q.source in ("builtin", f"curriculum:{mock.KIND_ROLE[kind]}")


def test_curriculum_has_dsa_and_scenario_roles(tmp_path: Path) -> None:
    roles = curriculum.load_roles(HubPaths(tmp_path))
    assert len(roles["dsa"].concepts) >= 20 and len(roles["scenario"].concepts) >= 12
    assert set(targets.ROLE_OF.values()) - {
        "ai-engineer",
        "agentic-engineering",
    } <= set(roles)
