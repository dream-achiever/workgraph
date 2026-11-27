# SPDX-License-Identifier: Apache-2.0
"""Today's one practice task, practice days and incident stories as
behavioural/scenario evidence (ADR-0077 §34). No model, no network."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from workgraph.agents import HubPaths
from workgraph.agents.career import stories
from workgraph.agents.study import cli_history, readiness

TODAY = dt.date.today()


def _story(i: int, score: float | None = None, day: str = "") -> dict[str, object]:
    return {
        "id": f"s{i}", "status": "confirmed", "title": f"T{i}",
        "themes": ["hardest"], "last_score": score,
        "last_drill": day or TODAY.isoformat(),
    }  # fmt: skip


def test_next_task_picks_the_weakest_round_in_target_order() -> None:
    rows = [
        {"round": "dsa", "level": "close", "next": "a"},
        {"round": "hld", "level": "gap", "next": "b"},
        {"round": "lld", "level": "gap", "next": "c"},
        {"round": "ai", "level": "ready", "next": "d"},
    ]
    assert readiness.next_task(rows) == rows[1]
    assert readiness.next_task([]) is None


def test_stories_drive_behavioural_next_step_and_count_as_answers(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    row = readiness.rows(paths, ["behavioural"], TODAY)[0]
    assert "career stories draft" in row["next"] and "0/6" in row["why"]
    stories.save(paths, {"stories": [_story(1), _story(2)]})
    row = readiness.rows(paths, ["scenario"], TODAY)[0]
    assert "career stories drill" in row["next"]
    stories.save(paths, {"stories": [_story(i, 8.0) for i in range(6)]})
    row = readiness.rows(paths, ["behavioural"], TODAY)[0]
    assert "answers 8.0/10" in row["why"] and row["level"] == "close"
    assert "career mock behavioural" in row["next"]
    assert readiness.rows(paths, ["hld"], TODAY)[0]["why"].count("stories") == 0


def test_practice_days_count_drills_and_ignore_old_ones(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    old = (TODAY - dt.timedelta(days=20)).isoformat()
    stories.save(paths, {"stories": [_story(1, 7.0), _story(2, 7.0, old)]})
    assert readiness.practice_days(paths, TODAY) == {TODAY.isoformat()}


def test_practice_line_without_target_uses_every_round(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    line = cli_history.practice_line(paths, TODAY)
    assert line.startswith(("dsa (no evidence)", "lld (no evidence)"))
