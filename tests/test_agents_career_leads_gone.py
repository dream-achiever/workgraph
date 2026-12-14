# SPDX-License-Identifier: Apache-2.0
"""Deleted job openings never show on the leads board (developer, 2026-12-14)."""

from __future__ import annotations

import datetime as dt
import io
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import applylink, board, fetch, gone, runner
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import write_obj
from workgraph.agents.study import feeds

NOW = dt.datetime(2026, 11, 24, 20, 0, tzinfo=dt.UTC)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def lead(i: str) -> Lead:
    return Lead(
        source="t",
        label="Test",
        url=f"https://jobs.example.com/j/{i}",
        title=f"Engineer {i}",
        company="SameCo",
        id=i,
        night="fit",
    )


def save_day(paths: HubPaths, day: str, ids: list[str]) -> None:
    write_obj(
        runner.day_path(paths, dt.date.fromisoformat(day)),
        {
            "day": day,
            "generated": f"{day}T19:30:00",
            "new_ids": ids,
            "leads": [lead(i).to_json() for i in ids],
        },
    )


# ------------------------------------------------------------ page check


class _Resp(io.BytesIO):
    def __init__(self, body: str, final: str) -> None:
        super().__init__(body.encode())
        self.final = final

    def geturl(self) -> str:
        return self.final


def _opener(body: str = "", final: str = "", code: int = 0) -> Any:
    def open_(req: Any, timeout: float) -> _Resp:
        if code:
            raise urllib.error.HTTPError(req.full_url, code, "x", None, None)  # type: ignore[arg-type]
        return _Resp(body, final or req.full_url)

    return open_


@pytest.fixture
def public(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(feeds, "public_url", lambda u: u)


@pytest.mark.usefixtures("public")
def test_a_closed_posting_that_still_answers_200_is_gone() -> None:
    url = "https://boards.greenhouse.io/acme/jobs/123"
    page = "<h1>Backend</h1><p>This job is no longer accepting applications.</p>"
    assert fetch.alive(url, _opener(page)) is False
    assert (
        fetch.alive(url, _opener("<p>Sorry, this position has been FILLED</p>"))
        is False
    )
    assert (
        fetch.alive(url, _opener("<h1>Backend Engineer</h1><p>Apply now</p>")) is True
    )


@pytest.mark.usefixtures("public")
def test_a_redirect_to_the_jobs_list_or_an_error_page_is_gone() -> None:
    url = "https://boards.greenhouse.io/acme/jobs/123"
    assert (
        fetch.alive(url, _opener("ok", "https://boards.greenhouse.io/acme?error=true"))
        is False
    )
    assert fetch.alive(url, _opener("ok", "https://boards.greenhouse.io/acme")) is False
    assert fetch.alive(url, _opener("ok", url + "/")) is True  # same page
    longer = "https://boards.greenhouse.io/acme/jobs/123-backend-engineer"
    assert fetch.alive(url, _opener("ok", longer)) is True  # the posting's own page
    other = "https://www.acme.com/careers/backend"
    assert fetch.alive(url, _opener("ok", other)) is True  # moved, not deleted


@pytest.mark.usefixtures("public")
def test_http_answers_gone_and_unsure() -> None:
    url = "https://jobs.example.com/j/1"
    assert fetch.alive(url, _opener(code=404)) is False
    assert fetch.alive(url, _opener(code=410)) is False
    assert fetch.alive(url, _opener(code=403)) is None  # bot wall: keep the job
    assert fetch.alive(url, _opener(code=429)) is None


# ------------------------------------------------------- board and run


def test_a_job_deleted_after_it_was_listed_leaves_the_board(paths: HubPaths) -> None:
    cfg = lcfg.LeadsConfig()
    lcfg.save(paths, cfg)
    save_day(paths, "2026-11-23", ["old", "kept"])
    save_day(paths, "2026-11-24", ["a", "b"])
    dead = {"https://jobs.example.com/j/old", "https://jobs.example.com/j/b"}
    found = gone.recheck(paths, lambda u: u not in dead, "2026-11-24")
    assert set(found) == {"old", "b"}
    b = board.build(paths, cfg, NOW)
    shown = {c.lead.id for c in [*b.new, *b.earlier, *b.board_only, *b.skipped]}
    assert shown == {"a", "kept"}
    assert "Engineer old" not in board.render(b, cfg, "t")


def test_each_open_job_is_checked_once_a_day_and_unsure_keeps_it(
    paths: HubPaths,
) -> None:
    save_day(paths, "2026-11-24", ["a", "b"])
    calls: list[str] = []

    def unsure(u: str) -> bool | None:
        calls.append(u)
        return None

    assert gone.recheck(paths, unsure, "2026-11-24") == {}
    assert len(calls) == 2 and gone.load(paths) == set()
    gone.recheck(paths, unsure, "2026-11-24")  # same day: no repeat work
    assert len(calls) == 2
    gone.recheck(paths, unsure, "2026-11-25")
    assert len(calls) == 4


def test_applied_and_hidden_jobs_are_not_checked_and_the_form_is(
    paths: HubPaths,
) -> None:
    save_day(paths, "2026-11-24", ["a", "b", "c"])
    pipeline.mark_applied(
        paths, lead_id="a", title="t", company="c", url="u", source="s", resume=""
    )
    write_obj(
        applylink.links_path(paths),
        {
            "c": applylink.ApplyLink(
                "https://acme.example/apply/c", "lever", "x"
            ).to_json()
        },
    )
    calls: list[str] = []

    def check(u: str) -> bool:
        calls.append(u)
        return "apply/c" not in u  # the employer's form is gone

    found = gone.recheck(paths, check, "2026-11-24", skip={"b"})
    assert sorted(calls) == [
        "https://acme.example/apply/c",
        "https://jobs.example.com/j/c",
    ]
    assert found == {"c": "https://acme.example/apply/c"}


def test_the_daily_run_never_lists_a_deleted_opening_again(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career.leads import sources

    monkeypatch.setattr(sources, "enabled", lambda cfg: [])
    monkeypatch.setattr(
        sources, "collect", lambda srcs, get, log: ([lead("x"), lead("y")], {})
    )
    cfg = lcfg.LeadsConfig(keep_unknown_type=True)
    lcfg.save(paths, cfg)
    first = runner.run(paths, cfg, fetch=lambda u: b"", now=NOW, alive=lambda u: True)
    ids = {k.id for k in first.kept}
    assert len(ids) == 2
    dead = sorted(ids)[0]
    gone.mark(paths, {dead: "https://jobs.example.com/j/x"}, "2026-11-24")
    later = NOW + dt.timedelta(days=1)
    res = runner.run(paths, cfg, fetch=lambda u: b"", now=later, alive=lambda u: True)
    assert {k.id for k in res.kept} == ids - {dead}
    assert res.dropped.get("dead link") == 1
