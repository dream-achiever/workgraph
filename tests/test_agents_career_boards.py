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
        if "greenhouse.io" not in url:  # the weekly look on the other kinds
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)  # type: ignore[arg-type]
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


def _answers(found: dict[str, object]):
    def fetch(url: str) -> bytes:
        for key, body in found.items():
            if key in url:
                return json.dumps(body).encode()
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)  # type: ignore[arg-type]

    return fetch


def test_a_moved_board_is_looked_for_under_the_same_name_on_the_other_kinds() -> None:
    fetch = _answers(
        {
            "ashbyhq.com/posting-api/job-board/quora": {
                "jobs": [{"title": "Senior ML Engineer"}]
            }
        }
    )
    assert boards.elsewhere("greenhouse:quora", fetch) == [
        {"board": "ashby:quora", "jobs": 1, "title": "Senior ML Engineer"}
    ]
    lever = _answers({"api.lever.co/v0/postings/x": [{"text": "SRE"}, {"text": "SWE"}]})
    assert boards.elsewhere("ashby:x", lever) == [
        {"board": "lever:x", "jobs": 2, "title": "SRE"}
    ]
    empty = _answers({"boards-api.greenhouse.io": {"jobs": []}})  # a board with no jobs
    assert boards.elsewhere("lever:x", empty) == []
    assert boards.elsewhere("lever:x", _answers({"lever": b"not json"})) == []


def test_the_look_elsewhere_runs_only_on_days_a_moved_board_is_asked() -> None:
    rows: dict[str, dict[str, object]] = {}
    calls: list[str] = []
    found = _answers({"ashbyhq.com": {"jobs": [{"title": "T"}]}})

    def fetch(url: str) -> bytes:
        calls.append(url)
        return found(url)

    for day in _days(2):
        boards.update(rows, {"greenhouse:q": GONE}, day)
        assert boards.look_elsewhere(rows, fetch, day) == []  # watched, not moved
    assert calls == []
    moved_on = D1 + dt.timedelta(days=2)
    boards.update(rows, {"greenhouse:q": GONE}, moved_on)
    assert boards.look_elsewhere(rows, fetch, moved_on) == ["greenhouse:q"]
    assert len(calls) == 2  # lever + ashby, once
    assert boards.look_elsewhere(rows, fetch, moved_on) == []  # not twice a day
    assert boards.look_elsewhere(rows, fetch, moved_on + dt.timedelta(days=1)) == []
    assert len(calls) == 2  # not asked that day: no look either
    assert rows["greenhouse:q"]["elsewhere"] == [
        {"board": "ashby:q", "jobs": 1, "title": "T"}
    ]


def test_the_health_issue_names_the_new_home_and_the_command_but_changes_nothing(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    rows: dict[str, dict[str, object]] = {}
    for day in _days(3):
        boards.update(rows, {"greenhouse:quora": GONE, "lever:gone": GONE}, day)
    boards.look_elsewhere(
        rows,
        _answers(
            {"ashbyhq.com/posting-api/job-board/quora": {"jobs": [{"title": "SWE"}]}}
        ),
        _days(3)[-1],
    )
    boards.save(paths, rows)
    [issue] = providers.dead_boards(paths, D1)
    assert "same name lists 1 open job(s) on ashby:quora" in issue.advice
    assert "--add-company ashby:quora" in issue.advice
    assert issue.advice.count("same name lists") == 1  # lever:gone has no new home
    assert lcfg.load(paths).companies == []  # nothing added for the developer
