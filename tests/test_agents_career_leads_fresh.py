# SPDX-License-Identifier: Apache-2.0
"""Just posted leads, sign-in job site links and bookmarked company boards.

Nothing here touches the network or a real browser profile: fetches are
fakes and bookmarks are a hand-made Chrome profile under tmp_path.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_leads
from workgraph.agents.career.leads import (
    board,
    fresh,
    gone,
    jobsites,
    runner,
    sources,
)
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads.normalize import Lead, minutes_since, stamp_of
from workgraph.agents.career.store import write_obj

NOW = dt.datetime(2026, 12, 19, 10, 0, tzinfo=dt.UTC)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


@pytest.fixture
def cfg() -> lcfg.LeadsConfig:
    return lcfg.LeadsConfig(
        tz="Asia/Kolkata",
        country="India",
        regions=["APAC"],
        any_hours=True,
        fresh_minutes=10,
    )


def iso(minutes_ago: float) -> str:
    return (NOW - dt.timedelta(minutes=minutes_ago)).isoformat()


def gh_jobs(*jobs: tuple[str, str, str]) -> dict[str, Any]:
    """Greenhouse board JSON: (id, title, first_published)."""
    return {
        "jobs": [
            {
                "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{i}",
                "title": title,
                "company_name": "Acme",
                "first_published": when,
                "location": {"name": "Remote - India"},
                "content": "Contract role, remote, India.",
            }
            for i, title, when in jobs
        ]
    }


def only_acme(monkeypatch: pytest.MonkeyPatch, fresh_flag: bool = True) -> None:
    src = sources.Source("greenhouse:acme", "Acme", "greenhouse", "acme")
    src.fresh = fresh_flag
    slow = sources.Source("remotive", "Remotive", "remotive", "https://r.example/")
    monkeypatch.setattr(sources, "builtin", lambda: [src, slow])


def fetch_of(payload: dict[str, Any]) -> Any:
    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        if "greenhouse" in url:
            return json.dumps(payload).encode()
        raise AssertionError(f"fresh run asked a slow source: {url}")

    get.calls = calls  # type: ignore[attr-defined]
    return get


# ------------------------------------------------------------- post times


def test_stamp_of_keeps_exact_times_only() -> None:
    assert stamp_of("2026-12-19T09:55:00Z") == "2026-12-19T09:55:00Z"
    assert stamp_of("2026-12-19T15:25:00+05:30") == "2026-12-19T09:55:00Z"
    assert stamp_of(1766138100) == "2025-12-19T09:55:00Z"
    assert stamp_of(1766138100000) == "2025-12-19T09:55:00Z"
    assert stamp_of("Fri, 19 Dec 2026 09:55:00 +0000") == "2026-12-19T09:55:00Z"
    assert stamp_of("2026-12-19") == ""  # a bare date says nothing about minutes
    assert stamp_of("") == "" and stamp_of(None) == "" and stamp_of("soon") == ""


def test_minutes_since() -> None:
    x = Lead("t", "T", "https://e.com/1", "Eng", "Co", posted_at=stamp_of(iso(7)))
    assert minutes_since(x, NOW) == pytest.approx(7)
    assert minutes_since(Lead("t", "T", "u", "Eng", "Co"), NOW) is None


def test_adapters_keep_the_post_time() -> None:
    src = sources.Source("greenhouse:acme", "Acme", "greenhouse", "acme")
    got = sources.greenhouse(src, fetch_of(gh_jobs(("1", "Eng", iso(5)))))
    assert got[0].posted == "2026-12-19"
    assert got[0].posted_at == "2026-12-19T09:55:00Z"


def test_old_saved_leads_load_without_a_post_time() -> None:
    raw = {"source": "t", "label": "T", "url": "u", "title": "Eng", "company": "C"}
    assert Lead.from_json(raw).posted_at == ""


# ---------------------------------------------------------------- sources


def test_company_boards_and_marked_feeds_are_fresh() -> None:
    by = {s.name: s for s in sources.builtin()}
    assert by["greenhouse:anthropic"].fresh and by["himalayas"].fresh
    assert by["remoteok"].fresh and by["weworkremotely"].fresh
    # boards with call limits are never asked often
    assert not by["remotive"].fresh and not by["jobicy"].fresh


def test_bookmarked_boards_join_sources_once() -> None:
    cfg = lcfg.LeadsConfig(companies=["lever:zeta"])
    names = [s.name for s in sources.all_sources(cfg)]
    assert "greenhouse:newco" not in names  # default: as before
    out = sources.all_sources(cfg, ["greenhouse:newco", "lever:zeta"])
    added = [s for s in out if s.name == "greenhouse:newco"]
    assert len(added) == 1 and added[0].bookmarked and added[0].fresh
    assert [s.name for s in out].count("lever:zeta") == 1


# --------------------------------------------------------------- job sites


def test_board_of_reads_ats_urls() -> None:
    assert jobsites.board_of("https://boards.greenhouse.io/github/jobs/1") == (
        "greenhouse:github"
    )
    assert jobsites.board_of("https://job-boards.greenhouse.io/Turing") == (
        "greenhouse:turing"
    )
    assert jobsites.board_of(
        "https://boards.greenhouse.io/embed/job_app?for=quora&token=1"
    ) == ("greenhouse:quora")
    assert jobsites.board_of("https://jobs.lever.co/zeta/abc") == "lever:zeta"
    assert jobsites.board_of("https://jobs.ashbyhq.com/zapier/x") == "ashby:zapier"
    assert jobsites.board_of("https://www.linkedin.com/jobs/") == ""
    assert jobsites.board_of("https://boards.greenhouse.io/") == ""


def test_links_search_each_query_with_the_fresh_window() -> None:
    cfg = lcfg.LeadsConfig(
        country="India", fresh_minutes=10, site_queries=["inference engineer"]
    )
    rows = {r.site.name: r for r in jobsites.links(cfg)}
    text, url = rows["linkedin"].links[0]
    assert text == "inference engineer"
    assert "keywords=inference%20engineer" in url and "f_TPR=r600" in url
    assert "f_WT=2" in url and "location=India" in url and "sortBy=DD" in url
    assert "last 10 min" in rows["linkedin"].newest
    assert (
        rows["naukri"]
        .links[0][1]
        .startswith("https://www.naukri.com/inference-engineer-jobs?")
    )
    assert rows["outlier"].links == [
        ("Outlier", "https://app.outlier.ai/en/expert/opportunities")
    ]
    assert "wellfound" not in rows  # shown only when bookmarked


def test_links_without_fresh_use_a_day_and_your_words() -> None:
    cfg = lcfg.LeadsConfig(include=["forward deployed"])
    rows = {r.site.name: r for r in jobsites.links(cfg, {"wellfound": 3})}
    assert "f_TPR=r86400" in rows["linkedin"].links[0][1]
    assert "last 24 h" in rows["linkedin"].newest
    assert rows["linkedin"].links[0][0] == "forward deployed"
    assert rows["wellfound"].bookmarked == 3
    plain = lcfg.LeadsConfig()
    assert jobsites.queries(plain) == [jobsites.DEFAULT_QUERY]


def chrome_profile(home: Path, email: str, urls: list[str]) -> None:
    root = home / "Library/Application Support/Google/Chrome"
    (root / "Default").mkdir(parents=True)
    (root / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"user_name": email}}}})
    )
    children = [{"type": "url", "name": u, "url": u} for u in urls]
    (root / "Default/Bookmarks").write_text(
        json.dumps(
            {"roots": {"bookmark_bar": {"type": "folder", "children": children}}}
        )
    )


def test_bookmarks_give_boards_and_sites(tmp_path: Path) -> None:
    chrome_profile(
        tmp_path,
        "me@example.com",
        [
            "https://boards.greenhouse.io/github/jobs/1",
            "https://jobs.lever.co/zeta",
            "https://www.naukri.com/x",
            "https://wellfound.com/jobs",
            "https://angel.co/l/1",
            "https://example.com/blog",
        ],
    )
    on = lcfg.LeadsConfig(chrome_profile="me@example.com", bookmark_boards=True)
    boards, marks = jobsites.from_bookmarks(on, tmp_path)
    assert boards == ["greenhouse:github", "lever:zeta"]
    assert marks == {"naukri": 1, "wellfound": 2}
    off = lcfg.LeadsConfig(chrome_profile="me@example.com")
    assert jobsites.from_bookmarks(off, tmp_path)[0] == []  # default: no new sources
    # no profile chosen: other accounts' bookmarks are never read
    assert jobsites.from_bookmarks(lcfg.LeadsConfig(), tmp_path) == ([], {})


# --------------------------------------------------------------- fresh run


def test_fresh_run_keeps_just_posted_and_never_repeats(
    paths: HubPaths, cfg: lcfg.LeadsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    only_acme(monkeypatch)
    get = fetch_of(
        gh_jobs(
            ("1", "Backend Engineer (Contract)", iso(4)),
            ("2", "Platform Engineer (Contract)", iso(60 * 5)),
            ("3", "Data Engineer (Contract)", iso(60 * 30)),  # older than a day
        )
    )
    res = fresh.run(paths, cfg, fetch=get, now=NOW)
    assert [x.title for x in res.new] == [
        "Backend Engineer (Contract)",
        "Platform Engineer (Contract)",
    ]
    assert [x.title for x in res.hot] == ["Backend Engineer (Contract)"]
    assert all("greenhouse" in u for u in get.calls)  # slow boards not asked
    day = fresh.day_path(paths, dt.date(2026, 12, 19))
    assert len(json.loads(day.read_text())["new_ids"]) == 2
    again = fresh.run(paths, cfg, fetch=get, now=NOW + dt.timedelta(minutes=10))
    assert again.new == [] and again.hot == []  # no repeat work
    # the buttons find a just-posted lead like any other
    assert runner.find_lead(paths, res.new[0].id).title == res.new[0].title


def test_fresh_run_skips_leads_the_daily_run_already_has(
    paths: HubPaths, cfg: lcfg.LeadsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    only_acme(monkeypatch)
    get = fetch_of(gh_jobs(("1", "Backend Engineer (Contract)", iso(4))))
    first = fresh.run(paths, cfg, fetch=get, now=NOW)
    write_obj(runner.seen_path(paths), {first.new[0].id: {"first": "2026-12-18"}})
    fresh.day_path(paths, dt.date(2026, 12, 19)).unlink()
    assert fresh.run(paths, cfg, fetch=get, now=NOW).new == []


def test_fresh_run_drops_by_the_same_rules(
    paths: HubPaths, cfg: lcfg.LeadsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    only_acme(monkeypatch)
    cfg.exclude = ["backend"]
    get = fetch_of(gh_jobs(("1", "Backend Engineer (Contract)", iso(4))))
    assert fresh.run(paths, cfg, fetch=get, now=NOW).new == []


def test_live_boards_skip_closed_bookmarked_boards(paths: HubPaths) -> None:
    boards = ["greenhouse:a", "greenhouse:b", "lever:c"]
    assert fresh.live_boards(paths, boards) == boards  # before the first daily run
    write_obj(
        runner.day_path(paths, dt.date(2026, 12, 19)),
        {"status": {"greenhouse:a": "3 leads", "greenhouse:b": "error: 404",
                    "lever:c": "0 leads"}},
    )  # fmt: skip
    assert fresh.live_boards(paths, boards) == ["greenhouse:a"]


def test_ago_and_notification() -> None:
    assert fresh.ago(7.9) == "7 min ago" and fresh.ago(130) == "2 h ago"
    assert fresh.ago(3 * 1440) == "3 d ago"
    x = Lead("t", "T", "u", "Eng", "Acme", posted_at=stamp_of(iso(3)))
    title, body = fresh.notification([x], NOW) or ("", "")
    assert "1 job" in title and body == "Eng — Acme (3 min ago)"
    assert fresh.notification([], NOW) is None


# ------------------------------------------------------------------ board


def test_board_shows_just_posted_first_newest_first(
    paths: HubPaths, cfg: lcfg.LeadsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    only_acme(monkeypatch)
    get = fetch_of(
        gh_jobs(
            ("1", "Older Engineer (Contract)", iso(90)),
            ("2", "Newest Engineer (Contract)", iso(2)),
        )
    )
    fresh.run(paths, cfg, fetch=get, now=NOW)
    b = board.build(paths, cfg, now=NOW)
    assert [c.lead.title for c in b.just_posted] == [
        "Newest Engineer (Contract)",
        "Older Engineer (Contract)",
    ]
    page = board.render(b, cfg, "tok")
    assert page.index("Just posted") < page.index("Newest Engineer")
    assert "posted 2 min ago — apply first" in page
    assert "posted 1 h ago" in page and 'name="board-poll" content="60"' in page
    assert json.loads(board.state(b))["just_posted"] == 2
    # gone.open_leads rechecks just-posted jobs too
    monkeypatch.setattr(lcfg, "load", lambda _p: cfg)
    assert {x.title for x in gone.open_leads(paths)} >= {"Newest Engineer (Contract)"}


def test_board_unchanged_when_off(paths: HubPaths) -> None:
    cfg = lcfg.LeadsConfig()
    page = board.render(board.build(paths, cfg, now=NOW), cfg, "tok")
    assert "Just posted" not in page and "need your sign-in" not in page
    assert 'name="board-poll" content="600"' in page


def test_board_lists_sign_in_sites_when_on(paths: HubPaths) -> None:
    cfg = lcfg.LeadsConfig(site_links=True, site_queries=["inference engineer"])
    page = board.render(board.build(paths, cfg, now=NOW), cfg, "tok")
    assert "need your sign-in" in page and "linkedin.com/jobs/search" in page
    assert "workgraph never reads these sites" in page


# ----------------------------------------------------------- config, schedule


def test_config_round_trip_and_checks(paths: HubPaths) -> None:
    cfg = lcfg.LeadsConfig(
        fresh_minutes=10,
        fresh_every_minutes=15,
        site_links=True,
        site_queries=["a b"],
        bookmark_boards=True,
    )
    lcfg.save(paths, cfg)
    back = lcfg.load(paths)
    assert (back.fresh_minutes, back.fresh_every_minutes) == (10, 15)
    assert back.site_links and back.bookmark_boards and back.site_queries == ["a b"]
    defaults = lcfg.LeadsConfig()
    assert defaults.fresh_minutes == 0 and not defaults.site_links
    assert not defaults.bookmark_boards
    for bad in ({"fresh_minutes": -1}, {"fresh_every_minutes": 2}):
        with pytest.raises(ValueError):
            lcfg.LeadsConfig(**bad).validate()  # type: ignore[arg-type]


def test_schedule_adds_the_fresh_job_only_when_on(paths: HubPaths) -> None:
    from workgraph.agents.schedule.model import load_jobs

    args = argparse.Namespace(action="install")
    cli_leads._schedule(args, paths, lcfg.LeadsConfig(), None)
    assert cli_leads.FRESH_JOB not in load_jobs(paths)
    on = lcfg.LeadsConfig(fresh_minutes=10, fresh_every_minutes=10)
    cli_leads._schedule(args, paths, on, None)
    job = load_jobs(paths)[cli_leads.FRESH_JOB]
    assert job.every_minutes == 10 and "fresh" in job.steps[0].argv
    assert not job.models  # rules only: never waits for model hours
    # its own lane: never queued behind a long main-lane job
    assert job.lane == cli_leads.FRESH_LANE == "leads"
    job.validate()  # a lane job must not be a model job
    assert load_jobs(paths)[cli_leads.JOB].lane == ""  # daily run unchanged
    cli_leads._schedule(args, paths, lcfg.LeadsConfig(), None)
    assert cli_leads.FRESH_JOB not in load_jobs(paths)  # turned off again
