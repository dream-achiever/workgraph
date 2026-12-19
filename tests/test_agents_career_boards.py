# SPDX-License-Identifier: Apache-2.0
"""Job boards that answer "not found" (ADR-0103): moved, asked weekly,
never removed, back when they answer."""

from __future__ import annotations

import datetime as dt
import json
import urllib.error
from pathlib import Path

import pytest

from workgraph.agents.career.leads import boards, runner, sources
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.context import HubPaths
from workgraph.agents.health import providers

D1 = dt.date(2026, 12, 19)
GONE = "error: HTTPError: HTTP Error 404: Not Found"


def _days(n: int) -> list[dt.date]:
    return [D1 + dt.timedelta(days=i) for i in range(n)]


def test_three_not_found_runs_on_three_days_mark_a_board_moved() -> None:
    rows: dict[str, dict[str, object]] = {}
    for i, day in enumerate(_days(3)):
        newly = boards.update(rows, {"lever:hotstar": GONE, "hn": GONE}, day)
        assert newly == (["lever:hotstar"] if i == 2 else [])
    row = rows["lever:hotstar"]
    assert row["state"] == "moved" and row["first_missing"] == "2026-12-19"
    assert "hn" not in rows  # not a company board


def test_three_runs_on_one_day_only_watch_the_board() -> None:
    rows: dict[str, dict[str, object]] = {}
    for _ in range(3):
        boards.update(rows, {"lever:x": GONE}, D1)
    assert rows["lever:x"].get("state") is None and rows["lever:x"]["missing_runs"] == 3


def test_other_errors_do_not_count_as_moved() -> None:
    rows: dict[str, dict[str, object]] = {}
    for day in _days(4):
        boards.update(rows, {"lever:x": "error: HTTPError: HTTP Error 503"}, day)
    assert rows == {}


def test_a_moved_board_is_asked_weekly_and_comes_back_when_it_answers() -> None:
    rows: dict[str, dict[str, object]] = {}
    for day in _days(3):
        boards.update(rows, {"lever:x": GONE}, day)
    moved_on = D1 + dt.timedelta(days=2)
    assert not boards.due(rows["lever:x"], moved_on + dt.timedelta(days=6))
    assert boards.due(rows["lever:x"], moved_on + dt.timedelta(days=7))
    boards.update(rows, {"lever:x": "12 leads"}, moved_on + dt.timedelta(days=7))
    assert rows["lever:x"] == {"last_ok": "2026-12-28"} and boards.watched(rows) == []


def _run_on(paths: HubPaths, day: dt.date, fetch_log: list[str], answer: bool) -> dict:
    cfg = lcfg.LeadsConfig(tz="Asia/Kolkata")

    def fetch(url: str) -> bytes:
        fetch_log.append(url)
        if not answer:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)  # type: ignore[arg-type]
        return json.dumps({"jobs": []}).encode()

    when = dt.datetime.combine(day, dt.time(19, 30), cfg.zone())
    res = runner.run(paths, cfg, fetch=fetch, now=when, alive=None)
    return res.status


@pytest.fixture
def one_board(monkeypatch: pytest.MonkeyPatch) -> None:
    board = sources._company("greenhouse:apolloio", builtin=False)
    monkeypatch.setattr(sources, "enabled", lambda _cfg, *_a: [board])


def test_a_leads_run_moves_a_dead_board_asks_it_weekly_and_never_turns_it_off(
    tmp_path: Path, one_board: None
) -> None:
    paths = HubPaths(tmp_path)
    asked: list[str] = []
    for day in _days(3):
        status = _run_on(paths, day, asked, answer=False)
    assert len(asked) == 3 and status["greenhouse:apolloio"] == GONE
    status = _run_on(paths, D1 + dt.timedelta(days=3), asked, answer=False)
    assert len(asked) == 3  # moved: not asked the next day
    assert status["greenhouse:apolloio"].startswith("moved: HTTP 404 since 2026-12-19")
    assert lcfg.load(paths).sources.get("greenhouse:apolloio") is None  # still on
    [issue] = providers.dead_boards(paths, D1)
    assert (issue.feature, issue.name) == ("career-leads", "boards-not-found")
    assert "greenhouse:apolloio" in issue.text and "never answered" in issue.advice
    assert "sources --recheck NAME" in issue.advice
    assert providers.lead_sources(paths, D1) == []  # no per-board issue as well
    status = _run_on(paths, D1 + dt.timedelta(days=9), asked, answer=True)
    assert len(asked) == 4 and status["greenhouse:apolloio"] == "0 leads"
    assert boards.watched(boards.load(paths)) == []  # back: nothing to report
    assert providers.dead_boards(paths, D1) == []


def test_the_grouped_issue_keeps_one_id_whatever_boards_are_in_it(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    rows: dict[str, dict[str, object]] = {}
    boards.update(rows, {"lever:a": GONE}, D1)
    boards.save(paths, rows)
    [one] = providers.dead_boards(paths, D1)
    boards.update(rows, {"lever:b": GONE}, D1)
    boards.save(paths, rows)
    [two] = providers.dead_boards(paths, D1)
    assert one.id == two.id and two.count == 2
