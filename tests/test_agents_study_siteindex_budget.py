# SPDX-License-Identifier: Apache-2.0
"""Site index job steps learn how long they take (2026-12-23): 8 runs were
killed at 900 s on 2026-12-22 in post-crawl steps whose fixed time guess
(UPKEEP_SECONDS = 120 s) was far under their real time (upkeep p95 300 s)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_budget as budget
from workgraph.agents.study import siteindex_job as job
from workgraph.agents.study import siteindex_run as run


def test_need_is_the_longest_recent_run_and_never_under_the_floor(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    assert budget.need(paths, "upkeep", 120) == 120  # nothing recorded yet
    for s in (80.0, 301.5, 90.0):
        budget.record(paths, "upkeep", s)
    assert budget.need(paths, "upkeep", 120) == 301.5
    for _ in range(budget.KEEP):
        budget.record(paths, "upkeep", 50.0)
    assert budget.need(paths, "upkeep", 120) == 120  # old slow runs age out


def test_late_says_why_only_when_the_time_left_is_short(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    budget.record(paths, "upkeep", 300.0)
    assert budget.late(paths, "upkeep", 120, None, 30) == ""  # typed by hand
    assert budget.late(paths, "upkeep", 120, 330.0, 30) == ""
    why = budget.late(paths, "upkeep", 120, 329.0, 30)
    assert why == "329s left of this run, it needs ~300s"


def test_a_broken_state_file_starts_again(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    budget.path(paths).parent.mkdir(parents=True)
    budget.path(paths).write_text("not json")
    assert budget.need(paths, "x", 5) == 5
    budget.record(paths, "x", 7)
    assert budget.need(paths, "x", 5) == 7


def test_timed_records_also_a_step_that_raised(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    ticks = iter([10.0, 52.0])
    with pytest.raises(ValueError), budget.timed(paths, "s", clock=lambda: next(ticks)):
        raise ValueError
    assert budget.need(paths, "s", 0) == 42.0


def test_upkeep_waits_when_its_recent_runs_were_longer_than_the_time_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    monkeypatch.setattr(run, "_left", lambda: 420.0)  # enough for the old 120 s
    assert run._upkeep_late(paths) == ""
    assert run._upkeep_late() == ""  # the old call, unchanged
    budget.record(paths, "upkeep", 300.0)
    assert run._upkeep_late(paths).startswith("420s left of this run")
    assert run._upkeep_late() == ""  # the old call still uses the fixed guess


def _job(paths: HubPaths, monkeypatch: pytest.MonkeyPatch, left: float | None) -> Any:
    called: list[str] = []
    monkeypatch.setattr(run, "_left", lambda: left)
    monkeypatch.setattr(run, "run", lambda *a, **k: {})
    monkeypatch.setattr(run, "_read_today", lambda *a: 0)
    monkeypatch.setattr(
        run, "review_step", lambda *a: called.append("review") or {"judged": 1}
    )
    monkeypatch.setattr(run, "remind", lambda *a: called.append("remind") or 3)
    logs: list[str] = []
    out = job.job(paths, online=True, log=logs.append)
    return out, called, logs


def test_the_job_runs_its_steps_by_hand_and_records_their_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    out, called, _ = _job(paths, monkeypatch, None)
    assert called == ["review", "remind"] and out["remind"] == 3
    assert out["review"] == {"judged": 1}
    assert {"review", "remind"} <= set(budget._load(paths))


def test_the_job_leaves_slow_steps_for_the_next_run_when_time_is_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    budget.record(paths, "review", 200.0)
    out, called, logs = _job(paths, monkeypatch, 100.0)
    assert called == ["remind"]  # remind needs 15 s + margin: it fits
    assert out["review"]["judged"] == 0 and "next run" in out["review"]["stopped"]
    assert any(m.startswith("site review waits for the next run") for m in logs)
    out, called, _ = _job(paths, monkeypatch, 20.0)
    assert called == [] and out["remind"] == 0
