# SPDX-License-Identifier: Apache-2.0
"""Goal gaps choose the day's concept (ADR-0077 §39.13)."""

from __future__ import annotations

from workgraph.agents.study import curriculum
from workgraph.agents.study import siteindex_concepts as sc

GRID = {
    "goals": [
        {
            "goal": "offer/cs-fundamentals",
            "gap": 0.3,
            "topics": [
                {"topic": "databas internal", "complete": False},
                {"topic": "tcp", "complete": True},
            ],
        },
        {
            "goal": "offer/lld",
            "gap": 0.0,
            "topics": [{"topic": "solid principl", "complete": False}],
        },
    ]
}


def test_bonus_is_the_gap_of_the_thin_topic_a_concept_names() -> None:
    bonus = sc.bonus_from(GRID)
    assert bonus("Database internals: B-trees vs LSM-trees") == 0.3
    assert bonus("TCP congestion control") == 0.0  # topic complete
    assert bonus("SOLID principles") == 0.0  # its track has no gap
    assert [t[2] for t in sc.weak_topics(GRID)] == ["databas internal"]


def test_next_concept_takes_the_gap_concept_first_and_ties_keep_order() -> None:
    role = curriculum.Role(
        "backend", "Backend", "x",
        ("Caching strategies", "Database internals: B-trees", "Rate limiting"),
    )  # fmt: skip
    bonus = sc.bonus_from(GRID)
    pick = curriculum.next_concept({"backend": role}, ["backend"], [],
                                   rank=lambda c: 1.0 - bonus(c))  # fmt: skip
    assert pick.concept == "Database internals: B-trees"
    flat = curriculum.next_concept({"backend": role}, ["backend"], [],
                                   rank=lambda c: 1.0)  # fmt: skip
    assert flat.concept == "Caching strategies"


def test_no_goals_no_bonus(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from workgraph.agents import HubPaths

    class Cfg:
        site_index = False

    assert sc.gap_bonus(HubPaths(tmp_path), Cfg()) is None
