# SPDX-License-Identifier: Apache-2.0
"""Site index (ADR-0077 §39): sign-in, practice, runner, CLI, MCP, schedule."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex import DAY, SITE, B, FakeWeb, _site
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_practice as practice
from workgraph.agents.study import siteindex_run as run
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import srs

ACCOUNT = "learner@example.com"


def _index(paths: HubPaths, **kw: Any) -> dict[str, Any]:
    _site(paths)
    return run.run(
        paths,
        get=FakeWeb(SITE),
        pause=0,
        today=DAY,
        is_signed=lambda h, host: False,
        signin_first=False,
        **kw,
    )


# ------------------------------------------------------------------ sign-in
def test_signed_in_looks_at_session_cookie_names_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(signin, "cookie_names", lambda *a, **k: ["csrftoken", "_ga"])
    assert not signin.signed_in(Path("/x"), "learn.example.org")
    monkeypatch.setattr(signin, "cookie_names", lambda *a, **k: ["sessionid"])
    assert signin.signed_in(Path("/x"), "learn.example.org")


def test_account_check_is_local_and_three_way() -> None:
    assert signin.account_check("<p>Hi Learner@Example.com</p>", ACCOUNT) == "match"
    assert signin.account_check("<p>you are someone@else.org</p>", ACCOUNT) == "other"
    assert signin.account_check("<p>contact support@site.com</p>", ACCOUNT) == "unknown"
    assert signin.account_check("<p>x</p>", "") == "unknown"


def test_signed_run_sends_cookies_to_that_site_only_and_checks_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import cookies

    paths = HubPaths(tmp_path)
    _site(paths)
    pages = dict(SITE)
    pages[f"{B}/"] = SITE[f"{B}/"].replace(
        b"<h1>Learn</h1>", b"<p>learner@example.com</p>"
    )
    web = FakeWeb(pages)
    monkeypatch.setattr(cookies, "for_host", lambda *a, **k: {"sessionid": "s3cr3t"})
    out = run.run(
        paths,
        account=ACCOUNT,
        get=None,
        pause=0,
        today=DAY,
        is_signed=lambda h, host: True,
    )
    # get=None uses the module fetch (disabled in tests): wire our fake instead
    assert out["sites"]["learn.example.org"]["read"] == 0
    monkeypatch.setattr(run, "fetch", web)
    run.rebuild(paths, "learn.example.org")
    out = run.run(
        paths, account=ACCOUNT, pause=0, today=DAY, is_signed=lambda h, host: True
    )
    assert out["sites"]["learn.example.org"]["read"] >= 9
    sent = [(u, h) for u, h in web.calls if h.get("Cookie")]
    assert sent and all(u.startswith(B + "/") for u, _ in sent)
    with store.connect(paths, "learn.example.org", create=False) as con:
        assert store.get_meta(con, "account") == "match"
        assert store.get_meta(con, "signin")["signed"] is True
        assert (
            con.execute("SELECT COUNT(*) FROM pages WHERE signed=1").fetchone()[0] >= 9
        )
        blob = " ".join(
            str(store.get_meta(con, k)) for k in ("account", "signin", "site")
        )
        assert ACCOUNT not in blob  # the account is compared, never stored


def test_signin_todo_ranks_walls_and_skips_signed_sites(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _index(paths)
    sites = crawl.candidates(paths)
    rows = signin.todo(paths, sites, tmp_path, is_signed=lambda h, host: False)
    assert rows[0]["host"] == "learn.example.org" and rows[0]["walls"] == 1
    assert "sign-in" in rows[0]["why"]
    assert signin.todo(paths, sites, tmp_path, is_signed=lambda h, host: True) == []


def test_open_site_uses_macos_open_with_https_only() -> None:
    seen: list[list[str]] = []
    assert signin.open_site(
        "https://a.org/", "Google Chrome", lambda a: seen.append(a) or 0
    )
    assert seen == [["/usr/bin/open", "-a", "Google Chrome", "https://a.org/"]]
    assert not signin.open_site("http://a.org/", "Google Chrome", lambda a: 0)


# ----------------------------------------------------------------- practice
def test_cards_from_cheatsheets_and_questions_once(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    out = _index(paths)
    assert out["cards"] == 13  # 10 cheatsheet rows + 3 interview questions
    deck = json.loads(practice.deck_path(paths).read_text())
    qs = [q["q"] for q in deck["questions"]]
    assert "cmd0: what is it / what does it do?" in qs
    assert "What is consistent hashing?" in qs
    assert all(q["source"].startswith(B) for q in deck["questions"])
    state = srs.load(paths)
    assert f"{practice.DECK_KEY}#13" in state["items"]
    assert practice.cards(paths, day=DAY) == 0  # never twice


def test_cards_with_goal_only_come_from_goal_pages_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before: an off-goal cheatsheet (Redis release notes, NumPy questions)
    still filled the deck with goal_only on; now only goal pages do, and a
    site never scored for a goal keeps all its cards."""
    paths = HubPaths(tmp_path)
    monkeypatch.setattr(practice, "cards", lambda *a, **k: 0)
    _index(paths)
    monkeypatch.undo()
    with store.connect(paths, "learn.example.org") as con:
        con.execute("UPDATE pages SET content=0.1 WHERE kind='cheatsheet'")
        con.execute("UPDATE pages SET content=0.9 WHERE kind='interview'")
        con.execute(
            "INSERT INTO page_goal (url, goal, content, hub, why) "
            "SELECT url, 'sd', content, 0, '[]' FROM pages"
        )
    cfg = cfgmod.load(paths)
    cfg.goal_only = True
    cfgmod.save(paths, cfg)
    assert practice.cards(paths, day=DAY) == 3  # interview questions, no cheats
    deck = json.loads(practice.deck_path(paths).read_text())
    qs = [q["q"] for q in deck["questions"]]
    assert "What is consistent hashing?" in qs
    assert not any(q.startswith("cmd0") for q in qs)
    with store.connect(paths, "learn.example.org") as con:
        con.execute("DELETE FROM page_goal")  # never scored: nothing to judge by
    assert practice.cards(paths, day=DAY) == 10


def test_next_lessons_problems_week_and_done(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _index(paths)
    (first,) = practice.next_lessons(paths, 1)
    assert first["url"] == f"{B}/courses/sd/intro" and first["of"] == 3
    practice.mark_done(paths, f"{B}/courses/sd/intro", DAY)
    (second,) = practice.next_lessons(paths, 1)
    assert second["url"] == f"{B}/courses/sd/caching" and second["finished"] == 1
    week = practice.week(paths)
    assert week and week[0]["host"] == "learn.example.org"
    t = practice.today(paths)
    assert t["lessons"] and set(t) == {"lessons", "problems", "week"}


# ------------------------------------------------------------------- runner
def test_tick_needs_network_rotates_and_respects_the_day_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    _site(paths)
    assert run.tick(paths, online=False) == {}
    signin.choose(paths, "learn.example.org", "public")
    monkeypatch.setattr(run, "fetch", FakeWeb(SITE))
    first = run.tick(paths, True, today=DAY, pause=0, is_signed=lambda h, host: False)
    assert (
        first["sites"]["learn.example.org"]["read"] == run.PAGES_PER_TICK
        or first["sites"]["learn.example.org"]["stopped"]
    )
    again = run.tick(paths, True, today=DAY, pause=0, is_signed=lambda h, host: False)
    assert again["sites"] == {}  # one slice per site per day
    monkeypatch.setattr(run, "PAGES_PER_DAY", 1)
    assert run.tick(paths, True, today=DAY) == {"stopped": "daily limit"}


def test_rebuild_drops_only_the_named_index(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _index(paths)
    with store.connect(paths, "other.example.net") as con:
        store.set_meta(con, "x", 1)
    assert run.rebuild(paths, "learn.example") == ["learn.example.org"]
    assert store.hosts(paths) == ["other.example.net"]


# ---------------------------------------------------------- CLI, MCP, config
def _cli(argv: list[str], paths: HubPaths, capsys: pytest.CaptureFixture[str]) -> str:
    from workgraph.agents.study import cli

    parser = cli.argparse.ArgumentParser()
    s = parser.add_subparsers(dest="study_command")
    cli.cli_site.add_parsers(s)
    args = parser.parse_args(argv)
    cfg = cfgmod.load(paths)
    assert cli.cli_site.HANDLERS["site"](args, paths, cfg) in (0, 1)
    return capsys.readouterr().out


def test_cli_commands_on_an_index(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    _index(paths)
    capsys.readouterr()
    assert "learn.example.org" in _cli(["site", "candidates"], paths, capsys)
    assert "learn.example.org" in _cli(["site", "status"], paths, capsys)
    off = _cli(["site", "offers", "learn.example.org"], paths, capsys)
    assert "offers:" in off and "cheatsheet" in off and "course" in off
    assert (
        "consistent"
        in _cli(["site", "explore", "consistent hashing"], paths, capsys).lower()
    )
    assert "Q: What is consistent hashing?" in _cli(
        ["site", "explain", "consistent hashing"], paths, capsys
    )
    assert "lesson 1/3" in _cli(["site", "today"], paths, capsys)
    assert "learn.example.org" in _cli(["site", "week"], paths, capsys)
    assert "learn.example.org" in _cli(["site", "signin"], paths, capsys)
    out = _cli(
        [
            "site",
            "path",
            "learn.example.org",
            f"{B}/courses/sd/intro",
            f"{B}/courses/sd/sharding",
        ],
        paths,
        capsys,
    )
    assert " 3. " in out
    assert "saved" in _cli(["site", "account", ACCOUNT], paths, capsys)
    assert cfgmod.load(paths).site_account == ACCOUNT
    assert ACCOUNT in _cli(["site", "account"], paths, capsys)
    _cli(["site", "account", "--clear"], paths, capsys)
    assert cfgmod.load(paths).site_account == ""
    _cli(["site", "done", f"{B}/courses/sd/intro"], paths, capsys)
    assert "lesson 2/3" in _cli(["site", "today"], paths, capsys)


def test_cli_with_nothing_indexed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    assert "no website indexed" in _cli(["site", "status"], paths, capsys)
    assert "nothing found" in _cli(["site", "explore", "x"], paths, capsys)
    assert "no bookmarked websites" in _cli(["site", "candidates"], paths, capsys)
    assert "nothing yet" in _cli(["site", "today"], paths, capsys)


def test_config_defaults_and_round_trip(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    cfg = cfgmod.load(paths)
    assert cfg.site_index and cfg.site_account == "" and cfg.site_browser
    cfg.site_index, cfg.site_account = False, ACCOUNT
    cfgmod.save(paths, cfg)
    again = cfgmod.load(paths)
    assert not again.site_index and again.site_account == ACCOUNT


def test_mcp_site_explore(tmp_path: Path) -> None:
    from workgraph.mcp.server import build_site_explore

    paths = HubPaths(tmp_path)
    assert "no match" in build_site_explore("x", paths=paths)
    _index(paths)
    out = build_site_explore("cache eviction", paths=paths)
    assert out.startswith("workgraph_site_explore source=site-index matches=")
    assert f"{B}/courses/sd/caching" in out and "next:" in out


def test_scheduled_step_runs_the_tick_and_respects_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import bookmarks_daily, cli

    paths = HubPaths(tmp_path)
    calls: list[Any] = []
    monkeypatch.setattr(bookmarks_daily, "daily", lambda *a, **k: {})
    monkeypatch.setattr(run, "tick", lambda *a, **k: calls.append(a) or {})
    cfg = cfgmod.load(paths)
    cli._bookmarks_step(paths, cfg)
    assert len(calls) == 1 and calls[0][2] == cfg.site_account
    cfg.site_index = False
    cli._bookmarks_step(paths, cfg)
    assert len(calls) == 1
    cfg.site_index, cfg.bookmarks = True, False
    cli._bookmarks_step(paths, cfg)
    assert len(calls) == 1

    def boom(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(run, "tick", boom)
    cfg.bookmarks = True
    cli._bookmarks_step(paths, cfg)  # a failure is logged, never raised


# ------------------------------------------------------- Safari and Firefox
def test_safari_and_firefox_bookmarks_are_read(tmp_path: Path) -> None:
    import plistlib
    import sqlite3

    from workgraph.agents.study import bookmarks, bookmarks_browsers

    safari = tmp_path / bookmarks_browsers.SAFARI
    safari.parent.mkdir(parents=True)
    leaf = {
        "WebBookmarkType": "WebBookmarkTypeLeaf",
        "URLString": f"{B}/cheatsheet/",
        "URIDictionary": {"title": "Cheats"},
    }
    data = plistlib.dumps(
        {
            "Children": [
                {
                    "Title": "BookmarksBar",
                    "Children": [
                        {
                            "Title": "DSA",
                            "WebBookmarkType": "WebBookmarkTypeList",
                            "Children": [leaf],
                        }
                    ],
                },
                {
                    "Title": "com.apple.ReadingList",
                    "Children": [dict(leaf, URLString=f"{B}/x")],
                },
            ]
        },
        fmt=plistlib.FMT_BINARY,
    )
    safari.write_bytes(data)
    prof = tmp_path / bookmarks_browsers.FIREFOX / "abc.default"
    prof.mkdir(parents=True)
    con = sqlite3.connect(prof / "places.sqlite")
    con.executescript(
        "CREATE TABLE moz_places(id INTEGER PRIMARY KEY, url TEXT);"
        "CREATE TABLE moz_bookmarks(id INTEGER PRIMARY KEY, type INT, fk INT, "
        "parent INT, position INT, title TEXT, dateAdded INT);"
        "INSERT INTO moz_places VALUES (1, 'https://learn.example.org/courses/sd/'),"
        "(2, 'place:sort=8');"
        "INSERT INTO moz_bookmarks VALUES (1, 2, NULL, 0, 0, '', 0),"
        "(2, 2, NULL, 1, 0, 'toolbar', 0), (3, 2, NULL, 2, 0, 'Courses', 0),"
        "(4, 1, 1, 3, 5, 'SD course', 1764201600000000), (5, 1, 2, 3, 6, 'q', 0);"
    )
    con.commit()
    con.close()
    found = dict((b, f) for b, f in bookmarks.files(tmp_path, []))
    assert set(found) >= {"Safari", "Firefox"}
    sa = bookmarks.read_rows(found["Safari"])
    assert sa == [
        {
            "title": "Cheats",
            "url": f"{B}/cheatsheet/",
            "folder": "Favourites/DSA",
            "added": "",
            "position": 0,
        }
    ]
    ff = bookmarks.read_rows(found["Firefox"])
    assert ff == [
        {
            "title": "SD course",
            "url": "https://learn.example.org/courses/sd/",
            "folder": "toolbar/Courses",
            "added": "2025-11-27",
            "position": 5,
        }
    ]
    assert bookmarks_browsers.read_rows(tmp_path / "nothing.plist") == []
    bad = tmp_path / "bad" / "Bookmarks.plist"
    bad.parent.mkdir()
    bad.write_text("not a plist")
    assert bookmarks_browsers.safari(bad) == []


def test_repo_app_pages_and_file_rows_are_not_lessons() -> None:
    from workgraph.agents.study import siteindex_extract as ex

    raw = (
        "<html><main><a href='/a/r/issues'>Issues 3</a><a href='/a/r/pulls'>Pulls</a>"
        "<a href='/a/r/tree/main/.github'>.github</a>"
        "<a href='/a/r/tree/main/README.md'>README.md</a>"
        "<a href='/a/r/tree/main/01_Day'>01_Day_Introduction</a></main></html>"
    )
    got = ex.extract("https://code.example.org/a/r", raw)
    assert [t for _, t in got.outline] == ["01_Day_Introduction"]


# -------------------------------------------------------- public first
def _walls(paths: HubPaths, n: int) -> None:
    with store.connect(paths, "learn.example.org") as con:
        for i in range(n):
            store.enqueue(con, f"{B}/locked/{i}", 1, 1.0, "")
            store.mark(con, f"{B}/locked/{i}", "signin", DAY.isoformat())


def test_public_verdict_judges_from_the_pages_tried(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "learn.example.org") as con:
        assert signin.public_verdict(con)["enough"] is None  # nothing tried yet
    _walls(paths, 2)
    with store.connect(paths, "learn.example.org") as con:
        assert signin.public_verdict(con)["enough"] is None  # 2 walls: too few
    _walls(paths, 3)
    with store.connect(paths, "learn.example.org") as con:
        assert signin.public_verdict(con) == {"ok": 0, "walls": 3, "enough": False}


def test_public_first_indexes_a_site_with_login_and_waits_only_for_walls(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _site(paths)
    # the home page offers "Log in", but nothing is behind it: indexed public
    out = run.run(
        paths, get=FakeWeb(SITE), pause=0, today=DAY, is_signed=lambda h, host: False
    )
    assert out["waiting"] == [] and out["sites"]["learn.example.org"]["read"] >= 9
    assert signin.waiting(paths) == []
    with store.connect(paths, "learn.example.org") as con:
        gate = store.get_meta(con, "signin")
    assert gate["state"] == "public" and gate["public"]["enough"] is True
    # an expired session on a site whose public pages are enough: no re-sign-in
    out = run.run(
        paths, get=FakeWeb(SITE), pause=0, today=DAY, is_signed=lambda h, host: True
    )
    assert out["waiting"] == []
    # the public crawl met pages behind sign-in: now it is worth signing in
    _walls(paths, 5)
    out = run.run(
        paths, get=FakeWeb(SITE), pause=0, today=DAY, is_signed=lambda h, host: False
    )
    assert out["waiting"] == ["learn.example.org"]
    signin.choose(paths, "learn.example.org", "public")  # you say public is fine
    out = run.run(
        paths, get=FakeWeb(SITE), pause=0, today=DAY, is_signed=lambda h, host: False
    )
    assert out["waiting"] == []


# -------------------------------------------------------- signed in first
def test_login_detection() -> None:
    assert signin.offers_login("<a href='/users/sign_in'>Sign in</a>")
    assert not signin.offers_login("<p>just an article</p>")
    assert signin.logged_in("<a href='/logout'>Log out</a>") is True
    assert signin.logged_in("<a href='/login'>Log in</a>") is False
    assert signin.logged_in("<p>hi learner@example.com</p>", ACCOUNT) is True
    assert signin.logged_in("<p>article</p>") is None


def test_gate_waits_for_sign_in_then_indexes_signed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import cookies

    paths = HubPaths(tmp_path)
    _site(paths)
    signin.choose(paths, "learn.example.org", "signin")  # you want it signed
    web = FakeWeb(SITE)
    out = run.run(paths, get=web, pause=0, today=DAY, is_signed=lambda h, host: False)
    assert out["waiting"] == ["learn.example.org"] and out["sites"] == {}
    assert signin.waiting(paths) == ["learn.example.org"]
    assert web.calls == []  # you chose sign-in: nothing read before it
    # signed in now, and the page shows it: indexed with your session
    pages = dict(SITE)
    pages[f"{B}/"] = (
        SITE[f"{B}/"].replace(b"Log in", b"Log out").replace(b"/login", b"/logout")
    )
    signed_web = FakeWeb(pages)
    monkeypatch.setattr(run, "fetch", signed_web)
    monkeypatch.setattr(cookies, "for_host", lambda *a, **k: {"sessionid": "x"})
    out = run.run(paths, pause=0, today=DAY, is_signed=lambda h, host: True)
    assert out["sites"]["learn.example.org"]["read"] >= 9 and out["waiting"] == []
    assert signin.waiting(paths) == []


def test_expired_session_waits_and_public_or_skip_choices(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _site(paths)
    signin.choose(paths, "learn.example.org", "signin")
    # a cookie, but the page still offers sign-in: the session expired
    out = run.run(
        paths, get=FakeWeb(SITE), pause=0, today=DAY, is_signed=lambda h, host: True
    )
    assert out["waiting"] == ["learn.example.org"]
    signin.choose(paths, "learn.example.org", "public")
    out = run.run(
        paths, get=FakeWeb(SITE), pause=0, today=DAY, is_signed=lambda h, host: False
    )
    assert out["sites"]["learn.example.org"]["read"] >= 9
    signin.choose(paths, "learn.example.org", "skip")
    out = run.run(
        paths, get=FakeWeb(SITE), pause=0, today=DAY, is_signed=lambda h, host: False
    )
    assert out["skipped"] == ["learn.example.org"]
    signin.choose(paths, "learn.example.org", "")
    assert signin.choices(paths) == {}
    with pytest.raises(ValueError):
        signin.choose(paths, "x.org", "maybe")


def test_job_reminds_once_a_day_and_schedule_job_shape(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _site(paths)
    signin.choose(paths, "learn.example.org", "signin")
    posted: list[Any] = []
    out = run.job(
        paths,
        True,
        get=FakeWeb(SITE),
        pause=0,
        today=DAY,
        is_signed=lambda h, host: False,
        post=posted.append,
    )
    assert out["waiting"] == ["learn.example.org"] and out["remind"] == 1
    assert "1 bookmarked site waits for your sign-in" in posted[0][0][0]
    assert "study site signin --auto" in posted[0][0][1]
    run.job(
        paths,
        True,
        get=FakeWeb(SITE),
        pause=0,
        today=DAY,
        is_signed=lambda h, host: False,
        post=posted.append,
    )
    assert len(posted) == 1  # once a day
    assert run.job(paths, False) == {}
    j = run.schedule_job()
    j.validate()
    assert j.name == "study-sites" and j.requires == ["network"]
    assert j.steps[0].argv[-1] == "--scheduled" and not j.models


def test_study_schedule_installs_and_removes_the_sites_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.schedule.model import load_jobs
    from workgraph.agents.study import cli

    paths = HubPaths(tmp_path)
    cfg = cfgmod.load(paths)
    args = cli.argparse.Namespace(action="install")
    assert cli._schedule(args, paths, cfg) == 0
    assert "study-sites" in load_jobs(paths)
    weekly = load_jobs(paths)["study-sites-alive"]
    assert (weekly.every_minutes, weekly.requires) == (60, ["network"])
    assert weekly.steps[0].argv[-2:] == ["heal", "--scheduled"]  # repair first
    assert weekly.steps[-1].argv[-2:] == ["alive", "--scheduled"]
    out = capsys.readouterr().out
    assert "signed in first" in out and "follows renamed ones" in out
    assert "study site heal" in out
    assert cli._schedule(cli.argparse.Namespace(action="remove"), paths, cfg) == 0
    assert "study-sites" not in load_jobs(paths)
    assert "study-sites-alive" not in load_jobs(paths)
    cfg.site_index = False
    cli._schedule(args, paths, cfg)
    assert "study-sites" not in load_jobs(paths)
    assert "study-sites-alive" not in load_jobs(paths)


def test_cli_signin_choices_and_scheduled_index(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    _site(paths)
    assert "public" in _cli(
        ["site", "signin", "--public", "learn.example.org"], paths, capsys
    )
    assert signin.choices(paths) == {"learn.example.org": "public"}
    assert "removed" in _cli(
        ["site", "signin", "--undo", "learn.example.org"], paths, capsys
    )
    _cli(
        ["site", "index", "--scheduled"], paths, capsys
    )  # network off in tests: no crash


def test_job_daily_page_limit_is_a_setting_and_0_reads_around_the_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    monkeypatch.setattr(run, "_read_today", lambda p, d: 5000)  # a busy day
    monkeypatch.setattr(run, "run", lambda *a, **k: {"read": 1})
    monkeypatch.setattr(run, "review_step", lambda *a: {})
    monkeypatch.setattr(run, "remind", lambda *a: 0)
    no_signin = {"signin_step": lambda *a: {}}
    cfg = cfgmod.load(paths)
    assert cfg.site_pages_per_day == run.PAGES_PER_DAY
    # default: no count limit on goal pages, so a busy day still reads
    assert run.job(paths, True, today=DAY, cfg=cfg, **no_signin)["read"] == 1
    cfg.site_goal_limits = True  # the old caps: the daily limit stops the run
    assert run.job(paths, True, today=DAY, cfg=cfg, **no_signin)["stopped"] == (
        "daily limit"
    )
    assert run.job(paths, True, today=DAY)["stopped"] == "daily limit"  # no cfg
    cfg.site_pages_per_day = 0  # no daily limit
    assert run.job(paths, True, today=DAY, cfg=cfg, **no_signin)["read"] == 1
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).site_pages_per_day == 0  # kept in config.json
