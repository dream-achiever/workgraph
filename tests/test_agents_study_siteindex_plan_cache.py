# SPDX-License-Identifier: Apache-2.0
"""The planner reuses a site's rows until its index, the goals or the code
change, and the daily calibration runs once (2026-12-23: 45 s of planning in
every run, 300 s of calibration in model hours)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_coverage as cov
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_grid as grid
from workgraph.agents.study import siteindex_plan_cache as plan_cache
from workgraph.agents.study import siteindex_run_goal as run_goal
from workgraph.agents.study import siteindex_semantic as semantic
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 23)


def _put(paths: HubPaths, host: str, n: int, title: str = "Consensus") -> None:
    url = f"https://{host}/p/{n}"
    with store.connect(paths, host) as con:
        con.execute(
            "INSERT INTO pages(url, title, kind, headings, text, status, tier, "
            "quality) VALUES (?, ?, 'post', '[]', 'x', 'ok', 'intermediate', 0.7)",
            (url, title),
        )
        con.execute(
            "INSERT INTO page_goal(url, goal, content, hub, why) "
            "VALUES (?, 'sd', 0.8, 0, '[]')",
            (url,),
        )


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Hosts whose pages were matched again."""
    got: list[str] = []
    real = grid._site_pages

    def spy(paths: HubPaths, host: str, goals: list[Any]) -> list[Any]:
        got.append(host)
        return real(paths, host, goals)

    monkeypatch.setattr(grid, "_site_pages", spy)
    return got


def _pages(paths: HubPaths, g: gm.Goal) -> int:
    row = grid.build(paths, [g])["goals"][0]["topics"][0]
    return sum(row["roles"].values())


def test_only_a_changed_site_is_matched_again(tmp_path: Path, reads: list[str]) -> None:
    paths, g = HubPaths(home=tmp_path), gm.from_text("sd", "consensus")
    _put(paths, "a.org", 1)
    _put(paths, "b.org", 1)
    assert _pages(paths, g) == 2 and reads == ["a.org", "b.org"]
    reads.clear()
    assert _pages(paths, g) == 2 and reads == []
    _put(paths, "b.org", 2)
    assert _pages(paths, g) == 3 and reads == ["b.org"]


def test_a_new_goal_or_new_code_starts_again(
    tmp_path: Path, reads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, g = HubPaths(home=tmp_path), gm.from_text("sd", "consensus")
    _put(paths, "a.org", 1)
    _pages(paths, g)
    assert _pages(paths, gm.from_text("sd", "sharding")) == 0
    assert len(reads) == 2
    monkeypatch.setattr(plan_cache, "_code", lambda: "other")
    _pages(paths, g)
    assert len(reads) == 3


def test_a_broken_file_is_worked_out_again(tmp_path: Path, reads: list[str]) -> None:
    paths, g = HubPaths(home=tmp_path), gm.from_text("sd", "consensus")
    _put(paths, "a.org", 1)
    _pages(paths, g)
    (store.folder(paths, "a.org") / plan_cache.FILE).write_text("{half")
    assert _pages(paths, g) == 1 and len(reads) == 2


def test_uncovered_topics_follow_the_index(tmp_path: Path) -> None:
    paths, g = HubPaths(home=tmp_path), gm.from_text("sd", "consensus, sharding")
    _put(paths, "a.org", 1)
    first = cov.uncovered(paths, [g])
    assert cov.uncovered(paths, [g]) == first and len(first) == 1
    _put(paths, "a.org", 2, "Sharding")
    assert cov.uncovered(paths, [g]) == set()


def test_calibration_runs_once_a_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, g = HubPaths(home=tmp_path), gm.from_text("sd", "consensus")
    _put(paths, "a.org", 1)
    ran: list[int] = []
    monkeypatch.setattr(
        semantic.Semantic, "calibrate", lambda self, goals, vecs: ran.append(1)
    )
    ctx = run_goal.Ctx(sem=semantic.Semantic("fake"), embed=lambda *a: [])
    for day in (DAY, DAY, DAY + dt.timedelta(days=1)):
        run_goal.finish(paths, [g], ctx, day, lambda m: None)
    assert len(ran) == 2


def test_cosine_of_vectors_of_two_lengths_compares_what_both_have() -> None:
    assert semantic.cosine([1.0, 2.0, 3.0], [1.0, 1.0]) == 3.0
