# SPDX-License-Identifier: Apache-2.0
"""The best concept for the goal each day (ADR-0077 §39.15)."""

from __future__ import annotations

import pytest

from workgraph.agents.study import curriculum
from workgraph.agents.study.config import StudyConfig

R = curriculum.Role
ROLES = {
    "backend": R("backend", "Backend", "", ("Design a URL shortener", "Rate limiting")),
    "dsa": R("dsa", "DSA", "", ("Two pointers", "Heaps")),
    "ai": R("ai", "AI", "", ("RAG evaluation", "Agent memory")),
    "agentic": R("agentic", "Agentic", "", ("Tool calling",)),
}
# lower = better: rate limiting and agent memory are the goal's thin topics
RANK = {
    "rate limiting": 0.1,
    "design a url shortener": 0.6,
    "two pointers": 0.9,
    "heaps": 0.95,
    "rag evaluation": 0.5,
    "agent memory": 0.2,
    "tool calling": 0.4,
}


def rank(c: str) -> float:
    return RANK.get(c.strip().lower(), 1.0)


def test_best_takes_the_goal_concept_of_another_role_not_the_rotation_one() -> None:
    # rotation lands on dsa (2nd), but a backend concept helps the goal most
    hist = [{"concept": "Old", "role": "ai"}]
    old = curriculum.next_concept(ROLES, ["backend", "dsa"], hist, rank=rank)
    assert (old.role.id, old.concept) == ("dsa", "Two pointers")
    hist = [{"concept": "Old", "role": "dsa"}, {"concept": "Old2", "role": "ai"}]
    new = curriculum.next_concept(ROLES, ["backend", "dsa"], hist, rank=rank, best=True)
    got = (new.role.id, new.concept, new.source)
    assert got == ("backend", "Rate limiting", "best")
    assert "next: Design a URL shortener" in new.why


def test_a_role_studied_yesterday_waits_unless_it_is_far_better() -> None:
    hist = [{"concept": "x", "role": "backend"}]
    pick = curriculum.next_concept(
        ROLES, ["backend", "dsa"], hist, rank=rank, best=True
    )
    # far better: Rate limiting 0.1 + 0.6 = 0.7 still beats Two pointers 0.9
    assert pick.concept == "Rate limiting"
    hist = [{"concept": "x", "role": "backend"}]
    flat = curriculum.next_concept(
        ROLES, ["backend", "dsa"], hist, rank=lambda c: 0.5, best=True
    )
    assert flat.role.id == "dsa"  # equal value: the role not seen yesterday


def test_priority_days_stay_priority_and_pick_the_best_ai_concept() -> None:
    order = ["backend", "ai", "agentic"]
    pick = curriculum.next_concept(
        ROLES, order, [], rank=rank, priority=["ai", "agentic"], best=True
    )
    # day 0 is a priority day: the best AI-kind concept, never backend's 0.1
    assert (pick.role.id, pick.concept) == ("ai", "Agent memory")
    hist = [{"concept": "Agent memory", "role": "ai"}]
    nxt = curriculum.next_concept(
        ROLES, order, hist, rank=rank, priority=["ai", "agentic"], best=True
    )
    assert (nxt.role.id, nxt.concept) == ("backend", "Rate limiting")


def test_without_a_rank_best_changes_nothing() -> None:
    a = curriculum.next_concept(ROLES, ["backend", "dsa"], [])
    b = curriculum.next_concept(ROLES, ["backend", "dsa"], [], best=True)
    assert (a.role.id, a.concept, a.source) == (b.role.id, b.concept, b.source)


def test_every_pool_concept_done_falls_back_to_the_role_path() -> None:
    done = [{"concept": c, "role": "dsa"} for c in ("Two pointers", "Heaps")]
    roles = {"dsa": ROLES["dsa"]}
    pick = curriculum.next_concept(
        roles, ["dsa"], done, rank=rank, best=True, propose=lambda r, p: "Tries"
    )
    assert (pick.concept, pick.source) == ("Tries", "model")


@pytest.mark.parametrize(
    ("hist", "want"),
    [
        ([], 0.0),
        ([{"role": "a"}], 0.6),
        ([{"role": "a"}, {"role": "b"}], 0.3),
        ([{"role": "a"}, {"role": "b"}, {"role": "c"}], 0.15),
        ([{"role": "a"}, {"role": "b"}, {"role": "c"}, {"role": "d"}], 0.0),
    ],
)
def test_recent_penalty(hist: list[dict[str, str]], want: float) -> None:
    assert curriculum.recent_penalty("a", hist) == want


def test_a_role_no_interview_round_tests_loses_to_one_a_round_tests() -> None:
    # "dsa" has the better rank, but only "backend" is an interview round
    hist = [{"concept": "x", "role": "ai"}]

    def rb(r: str) -> float:
        return 0.7 if r == "backend" else 0.0

    pick = curriculum.next_concept(
        ROLES, ["dsa", "backend"], hist, rank=lambda c: 0.5, best=True, role_bonus=rb
    )
    assert pick.role.id == "backend"


def test_round_bonus_weights_rounds_by_readiness(monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    import datetime as dt

    from workgraph.agents.study import readiness, runner, targets

    rows = [
        {"round": "dsa", "level": "close"},
        {"round": "lld", "level": "no evidence"},
    ]
    monkeypatch.setattr(readiness, "rows", lambda *a, **k: rows)
    monkeypatch.setattr(targets, "active", lambda *a, **k: None)
    known = {"dsa", "lld", "cs-fundamentals"}
    bonus = runner._round_bonus(tmp_path, known, dt.date(2026, 12, 9), print)
    assert bonus is not None
    assert bonus("cs-fundamentals") == 0.0  # no interview round tests it
    assert bonus("lld") > bonus("dsa") > 0.0  # weaker readiness first


def test_round_bonus_error_means_no_weight(monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    import datetime as dt

    from workgraph.agents.study import readiness, runner

    def boom(*a, **k):  # type: ignore[no-untyped-def]
        raise OSError("disk")

    monkeypatch.setattr(readiness, "rows", boom)
    seen: list[str] = []
    assert (
        runner._round_bonus(tmp_path, {"dsa"}, dt.date(2026, 12, 9), seen.append)
        is None
    )
    assert "round weight not used" in seen[0]


def test_config_default_on_and_round_trips() -> None:
    from workgraph.agents.study.config import _from_raw

    assert StudyConfig().best_concept is True
    assert _from_raw({}).best_concept is True
    assert _from_raw({"best_concept": False}).best_concept is False
    assert StudyConfig(best_concept=False).to_json()["best_concept"] is False
