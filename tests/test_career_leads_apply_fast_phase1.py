# SPDX-License-Identifier: Apache-2.0
"""Faster job applications, phase 1 (2026-12-20):

1. a "just posted" lead with no direct form stays in "Just posted";
2. follow-ups say "overdue since <date>" / "due <date>", overdue first;
3. old per-board 404 issues fold into the one ``boards-not-found`` issue;
4. minutes per application, from the apply link opened to "I applied".
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.career import cli as career_cli
from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import applytime, board, serve
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.store import write_obj
from workgraph.agents.context import HubPaths
from workgraph.agents.health import issues, providers

FIXTURE = Path(__file__).parent / "fixtures" / "leads_fresh_2026-12-20.json"
NOW = dt.datetime(2026, 12, 20, 4, 50, tzinfo=dt.UTC)  # 10:20 in Kolkata
TZ = "Asia/Kolkata"


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


@pytest.fixture
def cfg(paths: HubPaths) -> lcfg.LeadsConfig:
    c = lcfg.LeadsConfig(tz=TZ, fresh_minutes=10)
    lcfg.save(paths, c)
    return c


def seed_fresh_2026_12_20(paths: HubPaths) -> list[str]:
    """The real 2026-12-20 case: 2 new fresh leads, each with a "board" link."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    fresh = data["fresh_file"]
    write_obj(lcfg.fresh_dir(paths) / "2026-12-20.json", fresh)
    write_obj(lcfg.leads_dir(paths) / "apply-links.json", data["apply_links"])
    return list(fresh["new_ids"])


# ------------------------------------------------- 1. "Just posted" stays


def test_fresh_leads_with_a_board_link_stay_in_just_posted(
    paths: HubPaths, cfg: lcfg.LeadsConfig
) -> None:
    ids = seed_fresh_2026_12_20(paths)
    b = board.build(paths, cfg, now=NOW)
    assert sorted(c.lead.id for c in b.just_posted) == sorted(ids)  # old: 0
    assert b.board_only == []
    page = board.render(b, cfg, "tok")
    assert page.count("Apply on the job board (We Work Remotely)") == 2
    assert page.index("Just posted") < page.index("Python Coding AI Trainer")
    assert json.loads(board.state(b))["just_posted"] == 2


def test_daily_run_board_links_still_go_to_board_only(
    paths: HubPaths, cfg: lcfg.LeadsConfig
) -> None:
    """The board-only rule is unchanged for the daily-run sections."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    day = dict(data["fresh_file"], fresh=False)
    write_obj(lcfg.leads_dir(paths) / "2026-12-20.json", day)
    write_obj(lcfg.leads_dir(paths) / "apply-links.json", data["apply_links"])
    b = board.build(paths, cfg, now=NOW)
    assert b.new == [] and len(b.board_only) == 2 and b.just_posted == []
    assert "Apply on the job board" not in board.render(b, cfg, "tok")


def test_an_earlier_days_fresh_lead_with_a_board_link_stays_board_only(
    paths: HubPaths, cfg: lcfg.LeadsConfig
) -> None:
    seed_fresh_2026_12_20(paths)
    b = board.build(paths, cfg, now=NOW + dt.timedelta(days=1))  # 12-21 now
    assert b.just_posted == [] and len(b.board_only) == 2


# ------------------------------------------------- 2. follow-up dates


def _job(jid: str, due: str, stage: str = "applied") -> dict[str, Any]:
    return {
        "id": jid,
        "title": f"T{jid}",
        "company": f"C{jid}",
        "stage": stage,
        "lead": "",
        "next_action": "follow up",
        "due": due,
        "history": [{"stage": stage, "at": "2026-12-01T10:00:00"}],
    }


def test_due_text_and_overdue_first() -> None:
    today = dt.date(2026, 12, 20)
    jobs = [
        _job("a", "2026-12-23"),
        _job("b", "2026-12-10"),
        _job("c", "2026-12-20"),
        _job("d", "2026-12-05"),
        _job("e", ""),
    ]
    assert pipeline.due_text(jobs[1], today) == "overdue since 2026-12-10"
    assert pipeline.due_text(jobs[2], today) == "due 2026-12-20"
    assert pipeline.due_text(jobs[0], today) == "due 2026-12-23"
    assert pipeline.due_text(jobs[4], today) == ""
    assert pipeline.due_text({"due": "soon"}, today) == ""
    assert [j["id"] for j in pipeline.overdue_first(jobs, today)] == list("dbace")


def test_reminders_show_overdue_since_first(paths: HubPaths) -> None:
    write_obj(
        pipeline.pipeline_path(paths),
        {
            "jobs": [
                _job("a", "2026-12-20"),
                _job("b", "2026-12-10"),
                _job("c", "2026-12-23"),
            ]
        },
    )
    lines = [
        x
        for x in career_cli.reminders(paths, dt.date(2026, 12, 20))
        if x.startswith("follow up")
    ]
    assert lines == [
        "follow up: follow up for Tb at Cb, overdue since 2026-12-10 "
        "(workgraph agents career jobs list)",
        "follow up: follow up for Ta at Ca, due 2026-12-20 "
        "(workgraph agents career jobs list)",
    ]


def test_jobs_list_marks_overdue_first_and_keeps_by_for_the_rest(
    paths: HubPaths,
    cfg: lcfg.LeadsConfig,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workgraph.agents.career import cli_leads

    write_obj(
        pipeline.pipeline_path(paths),
        {"jobs": [_job("aaaaaaaa", "2026-12-23"), _job("bbbbbbbb", "2026-12-10")]},
    )
    monkeypatch.setattr(cli_leads, "_today", lambda _p: dt.date(2026, 12, 20))
    args = argparse.Namespace(jobs_command="list", all=False, json=False)
    cli_leads._jobs(args, paths, None)
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("bbbbbbbb") and "overdue since 2026-12-10" in out[0]
    assert out[1].startswith("aaaaaaaa") and out[1].endswith(
        "next: follow up by 2026-12-23"
    )


# ------------------------------------------------- 3. one boards issue


def _found(feature: str, name: str, text: str) -> issues.Found:
    at = dt.datetime(2026, 12, 20, 11, 40)
    return issues.Found(feature, name, text, 1, at, at)


def test_board_404_duplicates_fold_into_boards_not_found() -> None:
    old = dt.datetime(2026, 12, 19, 23, 59)
    ledger: dict[str, issues.Entry] = {}
    gone = [
        issues.Found(
            "career-leads",
            "source-error",
            f"{b}: error: HTTPError: HTTP Error 404: Not Found",
            1,
            old,
            old,
        )
        for b in ("lever:hotstar", "greenhouse:vimeo")
    ]
    feat = issues.Found(
        "career-leads",
        "feature-error",
        "agents.career.leads.run/sources: source-error: HTTPError: "
        "HTTP Error 404: Not Found",
        1,
        old,
        old,
    )
    other = issues.Found(
        "career-leads",
        "source-error",
        "remoteok: error: HTTPError: HTTP Error 503",
        1,
        old,
        old,
    )
    issues.update(ledger, [*gone, feat, other], old)
    assert sum(e.state == "open" for e in ledger.values()) == 4
    now = dt.datetime(2026, 12, 20, 11, 45)
    # before the grouped issue exists, nothing is folded (no problem hidden)
    issues.update(ledger, [other], now)
    assert sum(e.state == "open" for e in ledger.values()) == 4
    group = dataclass_replace(
        _found("career-leads", "boards-not-found", "2 job board(s) answer ..."),
        now,
        replaces=providers.board_gone,
    )
    issues.update(ledger, [group, other], now)
    active = sorted(e.name for e in ledger.values() if e.state in issues.ACTIVE)
    assert active == ["boards-not-found", "source-error"]  # was 4 + 1
    assert ledger[other.id].state == "open"  # a 503 is not "not found"
    assert all(
        "folded into boards-not-found" in ledger[f.id].history[-2]
        for f in [*gone, feat]
    )
    # a later sighting opens it again: the fold never hides a new failure
    issues.update(ledger, [group, dataclass_replace(gone[0], now)], now)
    assert ledger[gone[0].id].state == "open"


def dataclass_replace(f: issues.Found, at: dt.datetime, **kw: Any) -> issues.Found:
    from dataclasses import replace

    return replace(f, first=at, last=at + dt.timedelta(minutes=1), **kw)


def test_board_gone_reads_only_career_leads_not_found() -> None:
    e = issues.Entry(
        "x",
        "career-leads",
        "source-error",
        "hn: error: HTTPError: HTTP Error 404: Not Found",
    )
    assert not providers.board_gone(e)  # not a company board
    e = issues.Entry(
        "x",
        "study-sites",
        "feature-error",
        "a/sources: source-error: HTTPError: HTTP Error 404",
    )
    assert not providers.board_gone(e)
    e = issues.Entry(
        "x",
        "career-leads-fresh",
        "feature-error",
        "agents.career.leads.fresh/sources: source-error: HTTPError: "
        "HTTP Error 410: Gone",
    )
    assert providers.board_gone(e)


# ------------------------------------------------- 4. minutes per application


def _at(minutes: float) -> dt.datetime:
    return NOW + dt.timedelta(minutes=minutes)


def test_minutes_per_application_from_open_to_applied(paths: HubPaths) -> None:
    applytime.record(paths, "a", "opened", _at(0))
    applytime.record(paths, "a", "applied", _at(12))
    applytime.record(paths, "b", "opened", _at(1))
    applytime.record(paths, "b", "opened", _at(20))  # the last open counts
    applytime.record(paths, "b", "applied", _at(26))
    applytime.record(paths, "c", "applied", _at(30))  # never opened: not counted
    applytime.record(paths, "d", "opened", _at(31))
    applytime.record(paths, "d", "applied", _at(71))
    applytime.record(paths, "d", "undo", _at(72))  # taken back
    med, n = applytime.median_minutes(paths, _at(80))
    assert (med, n) == (9.0, 2)
    old = applytime.median_minutes(paths, _at(80) + dt.timedelta(days=15))
    assert old == (None, 0)  # outside the 14 days
    rows = [json.loads(x) for x in applytime.path(paths).read_text().splitlines()]
    assert all(set(r) == {"id", "ev", "at"} for r in rows)  # only id + times


def test_no_events_counts_nothing(paths: HubPaths, cfg: lcfg.LeadsConfig) -> None:
    assert applytime.median_minutes(paths, NOW) == (None, 0)
    text = applytime.summary(paths, cfg, [], NOW)
    assert text == (
        "median minutes per application: none timed in the last "
        "14 days · 0 application(s) this week"
    )
    with pytest.raises(ValueError):
        applytime.record(paths, "a", "clicked")


def test_applications_this_week_from_the_pipeline(cfg: lcfg.LeadsConfig) -> None:
    def job(stage: str, at: str) -> dict[str, Any]:
        return {"stage": stage, "history": [{"stage": "applied", "at": at}]}

    jobs = [
        job("applied", "2026-12-14T09:00:00+05:30"),  # Monday: this week
        job("screen", "2026-12-19T09:00:00+05:30"),
        job("lead", "2026-12-18T09:00:00+05:30"),  # undone
        job("applied", "2026-12-13T23:00:00+05:30"),
    ]  # last week
    assert applytime.applied_this_week(jobs, cfg, NOW) == 2


def test_board_buttons_record_open_applied_and_undo(
    paths: HubPaths, cfg: lcfg.LeadsConfig
) -> None:
    ids = seed_fresh_2026_12_20(paths)
    # the buttons use the real clock, so the leads are "just posted" today
    seeded = lcfg.fresh_dir(paths) / "2026-12-20.json"
    seeded.rename(seeded.with_name(f"{lcfg.today(cfg).isoformat()}.json"))
    lead = ids[0]
    before = pipeline.load(paths)
    assert serve.act(paths, "opened", {"id": lead}) == {"ok": True}
    serve.act(paths, "applied", {"id": lead})
    evs = [json.loads(x)["ev"] for x in applytime.path(paths).read_text().splitlines()]
    assert evs == ["opened", "applied"]
    assert applytime.median_minutes(paths, dt.datetime.now(dt.UTC))[1] == 1
    page = board.render(board.build(paths, cfg), cfg, "tok")
    assert "median 0 min per application (last 14 days, 1 timed)" in page
    assert "1 application(s) this week" in page
    serve.act(paths, "undo", {"id": lead})
    assert applytime.median_minutes(paths, dt.datetime.now(dt.UTC)) == (None, 0)
    after = board.build(paths, cfg)
    assert lead in {c.lead.id for c in after.just_posted} and after.applied == []
    assert before == {"jobs": []}  # nothing in the pipeline before the press
    assert [j["stage"] for j in pipeline.load(paths)["jobs"]] == ["lead"]
    with pytest.raises(ValueError):
        serve.act(paths, "opened", {"id": "nope"})


def test_board_js_posts_opened_for_apply_links(
    paths: HubPaths, cfg: lcfg.LeadsConfig
) -> None:
    seed_fresh_2026_12_20(paths)
    page = board.render(board.build(paths, cfg, now=NOW), cfg, "tok")
    assert "fetch('/api/opened'" in page and 'data-open="1"' in page
    assert "addEventListener('auxclick',opened)" in page


def test_career_status_prints_the_measure_and_dated_follow_ups(
    paths: HubPaths, cfg: lcfg.LeadsConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    write_obj(pipeline.pipeline_path(paths), {"jobs": [_job("b", "2026-12-10")]})
    rc = career_cli._status(argparse.Namespace(), paths, None)  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert rc == 0
    assert "applying: median minutes per application: none timed" in out
    assert "overdue since 2026-12-10" in out


def test_dead_boards_issue_folds_the_old_per_board_issues(paths: HubPaths) -> None:
    from workgraph.agents.career.leads import boards

    rows: dict[str, dict[str, object]] = {}
    gone = "error: HTTPError: HTTP Error 404: Not Found"
    boards.update(rows, {"lever:hotstar": gone}, dt.date(2026, 12, 20))
    boards.save(paths, rows)
    [group] = providers.dead_boards(paths, dt.date(2026, 12, 20))
    assert group.replaces is providers.board_gone
    old = issues.Entry("x", "career-leads", "source-error", f"lever:hotstar: {gone}")
    ledger = {"x": old}
    issues.update(ledger, [group], dt.datetime(2026, 12, 20, 11, 45))
    assert (
        old.state == "quiet"
        and sum(e.state in issues.ACTIVE for e in ledger.values()) == 1
    )


def test_feature_log_board_404_is_not_raised_again(paths: HubPaths) -> None:
    """The 2026-12-19 feature-log rows (one per board) raise no feature-error;
    another source's 404 and a board's 503 still do."""
    from workgraph.agents.health import feature_events

    def ev(source: str, msg: str) -> dict[str, Any]:
        return {"v": "1", "at": "2026-12-19T11:31:29.636", "ev": "problem",
                "path": "career-leads/agents.career.leads.run/sources",
                "job": "career-leads", "kind": "source-error", "msg": msg,
                "ctx": {"source": source}}  # fmt: skip

    gone = "HTTPError: HTTP Error 404: Not Found"
    assert providers.board_gone_event(ev("greenhouse:github", gone))
    assert not providers.board_gone_event(ev("remoteok", gone))
    assert not providers.board_gone_event(ev("lever:x", "HTTPError: HTTP Error 503"))
    rows = [ev("greenhouse:github", gone), ev("lever:atlassian", gone)]
    folder = feature_events._dir(paths)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "2026-12-19.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )
    since = dt.date(2026, 12, 19)
    assert len(feature_events.found(paths, since)) == 1  # old behaviour kept
    assert feature_events.found(paths, since, skip=providers.board_gone_event) == []
    assert providers.feature_log(paths, since) == []
