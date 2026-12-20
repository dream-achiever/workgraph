# SPDX-License-Identifier: Apache-2.0
"""The "just posted" run made cheap, and its banners kept out of study blocks.

* fetch: a conditional GET (ETag / Last-Modified); a 304 reuses the cache.
* fresh: per-board backoff (a quiet board is asked less often, back to every
  run when it posts, never turned off); a run line for the job report.
* fresh_hold: banners held during a study block, ONE grouped banner after.
* schedule runner: a step's ``report:`` lines reach the job report.

Settings off = the behaviour before. No network, no real banner.
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import itertools
import json
import os
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_leads
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import fetch, fresh, fresh_hold, sources
from workgraph.agents.career.leads.normalize import Lead, stamp_of
from workgraph.agents.hub import feeds
from workgraph.agents.schedule import runner
from workgraph.agents.schedule.model import Job, Step
from workgraph.agents.schedule.runner import Env, StepResult

NOW = dt.datetime(2026, 12, 19, 10, 0, tzinfo=dt.UTC)  # 15:30 in Kolkata
URL = "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


@pytest.fixture
def cfg() -> lcfg.LeadsConfig:
    return lcfg.LeadsConfig(
        tz="Asia/Kolkata", country="India", any_hours=True, fresh_minutes=10
    )


def iso(minutes_ago: float, now: dt.datetime = NOW) -> str:
    return (now - dt.timedelta(minutes=minutes_ago)).isoformat()


# ---------------------------------------------------------------- fetch: 304


class FakeBoard:
    """A board that answers 200 with an ETag, then 304 while unchanged."""

    def __init__(self) -> None:
        self.body, self.etag = b'{"jobs": []}', '"v1"'
        self.sent: list[tuple[str, str]] = []
        self.plain = 0

    def if_changed(self, _url: str, etag: str, modified: str) -> Any:
        self.sent.append((etag, modified))
        if etag == self.etag:
            return None, {}
        return self.body, {"etag": self.etag}

    def get(self, _url: str) -> bytes:
        self.plain += 1
        return self.body


def test_a_304_reuses_the_cached_copy(tmp_path: Path) -> None:
    board, stats = FakeBoard(), fetch.Stats()
    get = fetch.cached(tmp_path, 0, board.get, if_changed=board.if_changed, stats=stats)
    assert get(URL) == board.body  # first: a full answer, its ETag kept
    assert get(URL) == board.body  # expired (max age 0): asked with the ETag
    assert board.sent == [("", ""), ('"v1"', "")]
    assert (stats.asked, stats.not_modified) == (2, 1)
    assert board.plain == 0  # a 304 never downloads the body again


def test_a_changed_board_is_read_again(tmp_path: Path) -> None:
    board, stats = FakeBoard(), fetch.Stats()
    get = fetch.cached(tmp_path, 0, board.get, if_changed=board.if_changed, stats=stats)
    get(URL)
    board.body, board.etag = b'{"jobs": [1]}', '"v2"'
    assert get(URL) == b'{"jobs": [1]}'
    assert stats.not_modified == 0
    assert get(URL) == b'{"jobs": [1]}' and stats.not_modified == 1


def test_a_304_keeps_the_copy_fresh_for_another_max_age(tmp_path: Path) -> None:
    board = FakeBoard()
    get = fetch.cached(tmp_path, 0, board.get, if_changed=board.if_changed)
    get(URL)
    (path,) = tmp_path.glob("*.bin")
    old = path.stat().st_mtime - 3600
    os.utime(path, (old, old))
    get(URL)
    assert path.stat().st_mtime > old  # confirmed current: touched


def test_without_if_changed_the_cache_is_as_before(tmp_path: Path) -> None:
    board = FakeBoard()
    get = fetch.cached(tmp_path, 3600, board.get)
    assert get(URL) == board.body and get(URL) == board.body
    assert board.plain == 1 and board.sent == []  # cached, never conditional
    assert list(tmp_path.glob("*.meta")) == []
    (tmp_path / "x.meta").write_text("{}")
    fetch.cached(tmp_path, 0, board.get)(URL)  # a refetch drops stale validators
    assert not any(p.name != "x.meta" for p in tmp_path.glob("*.meta"))


def test_http_get_if_changed_sends_validators_and_maps_304(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, str]] = []

    def opener(req: Any, **_kw: Any) -> Any:
        seen.append(dict(req.header_items()))
        raise urllib.error.HTTPError(req.full_url, 304, "nm", Message(), io.BytesIO())

    monkeypatch.setattr(feeds, "_OPENER", argparse.Namespace(open=opener))
    body, found = fetch.http_get_if_changed(URL, '"v1"', "Sat, 19 Dec 2026")
    assert body is None and found == {}
    assert seen[0]["If-none-match"] == '"v1"'
    assert seen[0]["If-modified-since"] == "Sat, 19 Dec 2026"


def test_http_get_if_changed_raises_other_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def opener(req: Any, **_kw: Any) -> Any:
        raise urllib.error.HTTPError(req.full_url, 404, "nf", Message(), io.BytesIO())

    monkeypatch.setattr(feeds, "_OPENER", argparse.Namespace(open=opener))
    with pytest.raises(urllib.error.HTTPError) as err:
        fetch.http_get_if_changed(URL, '"v1"')
    err.value.close()  # the caller (sources.collect) closes it


# ------------------------------------------------------------ fresh: backoff


def two_boards(monkeypatch: pytest.MonkeyPatch) -> None:
    a = sources.Source("greenhouse:quiet", "Quiet", "greenhouse", "quiet")
    b = sources.Source("greenhouse:busy", "Busy", "greenhouse", "busy")
    a.fresh = b.fresh = True
    monkeypatch.setattr(sources, "builtin", lambda: [a, b])


class Boards:
    """Greenhouse JSON per board; ``busy`` posts a new job on each call."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.n = 0

    def get(self, url: str) -> bytes:
        board = "busy" if "/busy/" in url else "quiet"
        self.asked.append(board)
        if board == "busy":
            self.n += 1
            when = (NOW + dt.timedelta(minutes=self.n)).isoformat()
            jobs = [(f"b{self.n}", f"Engineer {self.n} (Contract)", when)]
        else:
            jobs = [("q1", "Old Role (Contract)", "2026-12-01T00:00:00Z")]
        return json.dumps(
            {"jobs": [{"absolute_url": f"https://job-boards.greenhouse.io/{board}/jobs/{i}",
                       "title": t, "company_name": board, "first_published": w,
                       "location": {"name": "Remote"}, "content": "Contract."}
                      for i, t, w in jobs]}
        ).encode()  # fmt: skip


def asked_in(paths: HubPaths, cfg: lcfg.LeadsConfig, runs: int) -> list[set[str]]:
    boards = Boards()
    out = []
    for i in range(runs):
        boards.asked.clear()
        fresh.run(paths, cfg, fetch=boards.get, now=NOW + dt.timedelta(minutes=10 * i))
        out.append(set(boards.asked))
    return out


def test_a_quiet_board_is_asked_less_often_up_to_the_cap(
    paths: HubPaths, cfg: lcfg.LeadsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_boards(monkeypatch)
    cfg.fresh_backoff_runs, cfg.fresh_backoff_max = 2, 4
    runs = asked_in(paths, cfg, 40)
    quiet = [i + 1 for i, s in enumerate(runs) if "quiet" in s]
    gaps = [b - a for a, b in itertools.pairwise(quiet)]
    assert quiet[:3] == [1, 2, 3]  # every run until 2 runs at a pace saw nothing
    assert max(gaps) == 4 and gaps[-3:] == [4, 4, 4]  # slower, never past the cap
    assert len(quiet) < 20  # asked in under half of the 40 runs
    assert all("busy" in s for s in runs)  # a board that posts: every run


def test_a_resting_board_is_back_to_every_run_when_it_posts() -> None:
    rest = fresh.Backoff(run=1)
    asked = []
    for run in range(1, 30):
        rest.run = run
        if rest.due("b"):
            asked.append(run)
            rest.update("b", "2026-12-01T00:00:00Z", 1, 8)  # nothing new
    assert rest.boards["b"]["every"] == 8
    assert max(b - a for a, b in itertools.pairwise(asked)) <= 8
    rest.run = rest.boards["b"]["due"]
    rest.update("b", "2026-12-19T09:00:00Z", 1, 8)  # a new post
    assert rest.boards["b"]["every"] == 1
    assert rest.boards["b"]["due"] == rest.run + 1  # every run again


def test_boards_that_slow_down_together_are_spread_over_the_pace() -> None:
    rest = fresh.Backoff(run=1)
    names = [f"greenhouse:b{i}" for i in range(100)]
    per_run = []
    for run in range(1, 40):
        rest.run = run
        due = [n for n in names if rest.due(n)]
        per_run.append(len(due))
        for n in due:
            rest.update(n, "2026-12-01T00:00:00Z", 1, 4)
    assert per_run[:2] == [100, 100]
    assert max(per_run[-12:]) < 50  # not all 100 in one run, then none
    assert sum(per_run[-12:]) == 12 * 100 // 4  # each asked once every 4 runs


def test_no_board_is_ever_turned_off(
    paths: HubPaths, cfg: lcfg.LeadsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_boards(monkeypatch)
    cfg.fresh_backoff_runs, cfg.fresh_backoff_max = 1, 4
    runs = asked_in(paths, cfg, 60)
    quiet = [i for i, s in enumerate(runs) if "quiet" in s]
    gaps = [b - a for a, b in itertools.pairwise(quiet)]
    assert max(gaps) == 4 and quiet[-1] >= 55  # asked at least every 4 runs


def test_backoff_off_asks_every_board_every_run(
    paths: HubPaths, cfg: lcfg.LeadsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_boards(monkeypatch)
    cfg.fresh_backoff_runs = 0
    assert all(s == {"quiet", "busy"} for s in asked_in(paths, cfg, 10))
    assert not fresh.backoff_path(paths).exists()


def test_run_counts_and_logs_each_run(
    paths: HubPaths, cfg: lcfg.LeadsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_boards(monkeypatch)
    cfg.fresh_backoff_runs = 1
    boards = Boards()
    res = fresh.run(paths, cfg, fetch=boards.get, now=NOW)
    assert (res.boards, res.asked, res.resting) == (2, 2, 0)
    later = [NOW + dt.timedelta(minutes=10 * m) for m in (1, 2, 3)]
    rests = [fresh.run(paths, cfg, fetch=boards.get, now=t) for t in later]
    assert rests[0].asked == 2  # one run with nothing new: every 2 runs from now
    resting = [r for r in rests if r.resting]
    assert len(resting) == 1 and resting[0].asked == 1  # in one of the next two
    line = resting[0].report()
    assert "asked 1 of 2 board(s) (1 resting)" in line and "(304)" in line
    rows = [json.loads(x) for x in fresh.runs_path(paths).read_text().splitlines()]
    assert [r["asked"] for r in rows] == [2, *(r.asked for r in rests)]
    assert "seconds" in rows[0]


# --------------------------------------------------------- banners: hold


def hot_lead(n: int, minutes_ago: float, now: dt.datetime = NOW) -> Lead:
    return Lead(
        "greenhouse:acme", "Acme", f"https://x.example/{n}", f"Engineer {n}",
        "Acme", posted_at=stamp_of(iso(minutes_ago, now)),
    )  # fmt: skip


def test_block_end_in_the_leads_zone(cfg: lcfg.LeadsConfig) -> None:
    cfg.fresh_study_windows = ["15:00-16:00"]  # NOW is 15:30 in Kolkata
    end = fresh_hold.block_end(cfg, NOW)
    assert end is not None and (end.hour, end.minute) == (16, 0)
    assert fresh_hold.block_end(cfg, NOW + dt.timedelta(hours=1)) is None
    cfg.fresh_study_windows = ["23:00-01:00"]  # past midnight
    late = dt.datetime(2026, 12, 19, 18, 0, tzinfo=dt.UTC)  # 23:30 Kolkata
    end = fresh_hold.block_end(cfg, late)
    assert end is not None and end.day == 20 and end.hour == 1


def test_off_is_the_banner_as_before(paths: HubPaths, cfg: lcfg.LeadsConfig) -> None:
    cfg.fresh_study_windows = ["15:00-16:00"]  # a window alone holds nothing
    hot = [hot_lead(1, 3)]
    assert fresh_hold.banner(paths, cfg, hot, NOW) == fresh.notification(hot, NOW)
    assert fresh_hold.banner(paths, cfg, [], NOW) is None


def test_held_in_the_block_then_one_grouped_banner(
    paths: HubPaths, cfg: lcfg.LeadsConfig
) -> None:
    cfg.fresh_hold_during_study = True
    cfg.fresh_study_windows = ["15:00-16:00"]
    t1, t2 = NOW, NOW + dt.timedelta(minutes=10)
    assert fresh_hold.banner(paths, cfg, [hot_lead(1, 2, t1)], t1) is None
    assert fresh_hold.banner(paths, cfg, [hot_lead(2, 1, t2)], t2) is None
    assert fresh_hold.banner(paths, cfg, [], t2) is None  # still in the block
    after = NOW + dt.timedelta(minutes=31)  # 16:01: the block is over
    note = fresh_hold.banner(paths, cfg, [], after)
    assert note is not None
    title, body = note
    assert title == "Just posted: 2 job(s) — apply first"
    assert body.startswith("Engineer 2 — Acme") and "and 1 more" in body
    assert "2 held during your study block" in body
    assert not fresh_hold.held_path(paths).exists()
    assert fresh_hold.banner(paths, cfg, [], after) is None  # sent once


def test_outside_a_block_the_hold_changes_nothing(
    paths: HubPaths, cfg: lcfg.LeadsConfig
) -> None:
    cfg.fresh_hold_during_study = True
    cfg.fresh_study_windows = ["06:00-07:00"]
    hot = [hot_lead(1, 3)]
    assert fresh_hold.banner(paths, cfg, hot, NOW) == fresh.notification(hot, NOW)


def test_fresh_command_holds_then_posts_one_banner(
    paths: HubPaths,
    cfg: lcfg.LeadsConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.hub import notifier

    cfg.fresh_hold_during_study = True
    cfg.fresh_study_windows = ["15:00-16:00"]
    posted: list[list[tuple[str, str]]] = []
    monkeypatch.setattr(
        notifier, "post", lambda _p, items, **_k: posted.append(items) or 1
    )
    clock = {"now": NOW}

    def fake_run(*_a: Any, **_kw: Any) -> fresh.FreshResult:
        now = clock["now"]
        res = fresh.FreshResult(day="2026-12-19", boards=3, asked=1)
        if now < NOW + dt.timedelta(minutes=30):  # a hot lead in each run
            res.new = res.hot = [hot_lead(now.minute, 1, now)]
        return res

    class FakeDT(dt.datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:  # type: ignore[override]
            return clock["now"]

    fake_dt = argparse.Namespace(datetime=FakeDT, UTC=dt.UTC)
    monkeypatch.setattr(cli_leads.cli_leads_run, "dt", fake_dt)
    monkeypatch.setattr(fresh, "run", fake_run)
    monkeypatch.setattr(cli_leads, "bookmarked_boards", lambda *_a: [])
    args = argparse.Namespace(notify=True, quiet=True)
    for minutes in (0, 10, 20):  # inside the block: banners held
        clock["now"] = NOW + dt.timedelta(minutes=minutes)
        assert cli_leads._fresh(args, paths, cfg, None) == 0
    assert posted == []
    clock["now"] = NOW + dt.timedelta(minutes=35)  # after the block
    cli_leads._fresh(args, paths, cfg, None)
    assert len(posted) == 1 and len(posted[0]) == 1  # ONE grouped banner
    assert posted[0][0][0] == "Just posted: 3 job(s) — apply first"
    err = capsys.readouterr().err
    assert "report: just posted run: asked 1 of 3 board(s) (2 resting)" in err


# ----------------------------------------------------------- config keys


def test_new_settings_round_trip_and_checks(paths: HubPaths) -> None:
    cfg = lcfg.LeadsConfig()
    assert (cfg.fresh_backoff_runs, cfg.fresh_backoff_max) == (3, 4)
    assert not cfg.fresh_hold_during_study and cfg.fresh_study_windows == []
    cfg.fresh_hold_during_study, cfg.fresh_study_windows = True, ["06:00-08:00"]
    cfg.fresh_backoff_runs = 0
    lcfg.save(paths, cfg)
    back = lcfg.load(paths)
    assert back.fresh_hold_during_study and back.fresh_study_windows == ["06:00-08:00"]
    assert back.fresh_backoff_runs == 0
    for bad in (
        {"fresh_study_windows": ["6-8"]},
        {"fresh_backoff_max": 0},
        {"fresh_backoff_runs": -1},
    ):
        c = lcfg.LeadsConfig(**bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            c.validate()


# ------------------------------------------------- schedule: report lines


def _env(tail: str, exit_: int = 0) -> Env:
    env = Env()
    env.step = lambda argv, t, log, **kw: StepResult(argv, exit_, 1.0, tail)
    env.notify = lambda title, msg: True
    env.now = lambda: dt.datetime(2026, 12, 20, 12, 20)
    env.installing = lambda: False
    env.sleep = lambda s: None
    return env


def _job() -> Job:
    return Job(
        name="career-leads-fresh", steps=[Step(["workgraph", "x"])], every_minutes=10
    )


def test_a_steps_report_lines_reach_the_job_report(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    tail = "noise\nreport: just posted run: asked 9 of 108 board(s), 12.0s\nmore\n"
    r = runner.run_job(paths, _job(), env=_env(tail))
    assert r.steps[0]["notes"] == ["just posted run: asked 9 of 108 board(s), 12.0s"]
    text = runner.report_file(paths, "career-leads-fresh").read_text()
    assert "  - just posted run: asked 9 of 108 board(s), 12.0s" in text
    assert "noise" not in text  # a passing step still keeps no tail


def test_a_step_without_report_lines_is_reported_as_before(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    r = runner.run_job(paths, _job(), env=_env("lots of output"))
    assert "notes" not in r.steps[0]
    row = json.loads(runner.history_file(paths).read_text().splitlines()[-1])
    assert "notes" not in row["steps"][0]
    assert runner.step_notes("a\nreport: \nreport: x\n") == ["x"]


# ------------------------------------------------- study windows with days


def at_kolkata(y: int, mo: int, d: int, h: int, mi: int) -> dt.datetime:
    return dt.datetime(y, mo, d, h, mi, tzinfo=dt.timezone(dt.timedelta(hours=5.5)))


def test_a_weekday_window_holds_on_weekdays_only(cfg: lcfg.LeadsConfig) -> None:
    cfg.fresh_study_windows = ["Mon-Fri 09:00-17:30"]
    monday, friday = at_kolkata(2026, 12, 21, 9, 0), at_kolkata(2026, 12, 25, 17, 29)
    end = fresh_hold.block_end(cfg, monday)
    assert end is not None and (end.day, end.hour, end.minute) == (21, 17, 30)
    assert fresh_hold.block_end(cfg, friday) is not None
    assert fresh_hold.block_end(cfg, at_kolkata(2026, 12, 21, 17, 30)) is None  # ended
    assert fresh_hold.block_end(cfg, at_kolkata(2026, 12, 21, 8, 59)) is None
    assert fresh_hold.block_end(cfg, NOW) is None  # Saturday 15:30
    assert fresh_hold.block_end(cfg, at_kolkata(2026, 12, 20, 12, 0)) is None  # Sunday


def test_a_window_without_days_is_every_day_as_before(cfg: lcfg.LeadsConfig) -> None:
    cfg.fresh_study_windows = ["15:00-16:00"]
    assert fresh_hold.block_end(cfg, NOW) is not None  # Saturday
    assert fresh_hold.block_end(cfg, NOW + dt.timedelta(days=2)) is not None  # Monday


def test_day_lists_wrapping_ranges_and_past_midnight(cfg: lcfg.LeadsConfig) -> None:
    cfg.fresh_study_windows = ["Sat,Sun 10:00-12:00"]
    assert fresh_hold.block_end(cfg, at_kolkata(2026, 12, 20, 11, 0)) is not None
    assert fresh_hold.block_end(cfg, at_kolkata(2026, 12, 21, 11, 0)) is None
    cfg.fresh_study_windows = ["Fri-Mon 10:00-12:00"]  # Fri, Sat, Sun, Mon
    assert fresh_hold.block_end(cfg, at_kolkata(2026, 12, 21, 11, 0)) is not None
    assert fresh_hold.block_end(cfg, at_kolkata(2026, 12, 22, 11, 0)) is None  # Tue
    cfg.fresh_study_windows = ["Fri 23:00-01:00"]  # the day the block starts
    sat_late = at_kolkata(2026, 12, 26, 0, 30)  # Saturday 00:30, Friday's block
    end = fresh_hold.block_end(cfg, sat_late)
    assert end is not None and (end.day, end.hour) == (26, 1)
    assert fresh_hold.block_end(cfg, at_kolkata(2026, 12, 27, 0, 30)) is None


def test_the_weekday_hold_sends_one_banner_after_the_block(
    paths: HubPaths, cfg: lcfg.LeadsConfig
) -> None:
    cfg.fresh_hold_during_study = True
    cfg.fresh_study_windows = ["Mon-Fri 09:00-17:30"]
    mon = at_kolkata(2026, 12, 21, 10, 0)
    assert fresh_hold.banner(paths, cfg, [hot_lead(1, 2, mon)], mon) is None
    after = at_kolkata(2026, 12, 21, 17, 31)
    note = fresh_hold.banner(paths, cfg, [], after)
    assert note is not None and "1 held during your study block" in note[1]
    sat = NOW  # a weekend banner is not held
    hot = [hot_lead(2, 3)]
    assert fresh_hold.banner(paths, cfg, hot, sat) == fresh.notification(hot, sat)


@pytest.mark.parametrize(
    "bad", ["Mon-Fri9:00-17:30", "Xyz 09:00-10:00", "Mon-Fri 9:00-17:30",
            "Mon-Fri-Sat 09:00-10:00", "monday 09:00-10:00", "09:00-24:00"],
)  # fmt: skip
def test_a_bad_study_window_is_refused(cfg: lcfg.LeadsConfig, bad: str) -> None:
    cfg.fresh_study_windows = [bad]
    with pytest.raises(ValueError, match="fresh_study_windows"):
        cfg.validate()
