# SPDX-License-Identifier: Apache-2.0
"""Auto sign-in gaps seen live on 2026-12-25 (`study site signin --auto`).

1. A retina image name (`logo@2x.jpeg`) or an error tracker's key
   (`<hex>@o1.ingest.sentry.io`) read as an email made 5 sites "signed in with
   another account" (ably.com, tech.groww.in, learnsql.com ...).
2. That saved answer outlived the session: sites with no wall and no session
   were auto-signed in and opened every run.
3. A failing site was tried every day (ably.com timeout x7, no-google x5).
4. `--auto` by hand read the queue only: "no site waits" while the job
   named 5.
5. Sites the sign-in advice found off-goal on firm evidence still got a
   sign-in."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex_online import Calls, _cfg
from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_site
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_autosignin as auto
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_signin_advice as advice
from workgraph.agents.study import siteindex_signin_close as sclose
from workgraph.agents.study import siteindex_signin_job as sjob
from workgraph.agents.study import siteindex_store as store

ACC = "learner@example.com"
DAY = dt.date(2026, 12, 25)


# 1 --------------------------------------------------------- account check
@pytest.mark.parametrize(
    "page",
    [
        '<img src="/i/lxjnnni-eh1k9uph3vidbq@2x.jpeg">',
        '<img srcset="/a/ably-generic@2x-53a7dd8e.png 2x, logo@3x.gif">',
        '<script>dsn:"https://147b9178a5f342e697daf304ee2a9ef1@o438864.ingest.sentry.io/1"</script>',
    ],
)
def test_file_names_and_keys_are_not_another_account(page: str) -> None:
    assert signin.account_check(page, ACC, "site.example.com") == "unknown"


def test_a_real_other_address_is_still_another_account() -> None:
    page = "<span>signed in as jane.doe@gmail.com</span> logo@2x.jpeg"
    assert signin.account_check(page, ACC, "site.example.com") == "other"


# 2 ------------------------------------------------ other needs a session
HOST = "blog.example.com"


def _index(paths: HubPaths, host: str, *, walls: int = 0, login: bool = False) -> None:
    with store.connect(paths, host) as con:
        for i in range(5):
            con.execute(
                "INSERT INTO pages (url, status) VALUES (?, ?)",
                (f"https://{host}/p{i}", "signin" if i < walls else "ok"),
            )
        store.set_meta(con, "signin", {"state": "public", "login": login})
        store.set_meta(con, "account", "other")


@pytest.mark.parametrize("login", [False, True])
def test_saved_other_without_a_session_is_not_listed_as_another_account(
    tmp_path: Path, login: bool
) -> None:
    paths = HubPaths(tmp_path)
    _index(paths, HOST, login=login)
    site = [{"host": HOST, "url": f"https://{HOST}/"}]
    rows = signin.todo(paths, site, tmp_path, is_signed=lambda h, host: False)
    assert all(r["why"] != "signed in with another account" for r in rows)
    assert not [r for r in rows if signin.worth_opening(r, [])]
    # signed in now: the other account is real and listed, as before
    rows = signin.todo(paths, site, tmp_path, is_signed=lambda h, host: True)
    assert [r["why"] for r in rows] == ["signed in with another account"]


# 3 -------------------------------------------------------- failure back-off
def test_a_failing_site_backs_off_1_2_4_days_up_to_32() -> None:
    day = DAY.isoformat()
    assert sjob.auto_due({}, DAY)
    assert not sjob.auto_due({"auto": day}, DAY)
    assert sjob.auto_due({"auto": "2026-12-24", "fails": 1}, DAY)
    assert not sjob.auto_due({"auto": "2026-12-24", "fails": 2}, DAY)
    assert sjob.auto_due({"auto": "2026-12-23", "fails": 2}, DAY)
    assert not sjob.auto_due({"auto": "2026-12-22", "fails": 3}, DAY)
    assert not sjob.auto_due({"auto": "2026-11-24", "fails": 20}, DAY)  # 31 days
    assert sjob.auto_due({"auto": "2026-11-23", "fails": 20}, DAY)  # cap 32


def test_only_the_sites_own_failures_count() -> None:
    state: dict[str, Any] = {"s.example.com": {"fails": 3}}
    sjob.record_auto(
        state,
        {
            "t.example.com": "timeout",
            "g.example.com": "no-google",
            "n.example.com": "needs-you",  # Google wants your password
            "c.example.com": "closed",  # the browser went away
            "s.example.com": "signed",
        },
    )
    assert state["t.example.com"]["fails"] == 1
    assert state["g.example.com"]["fails"] == 1
    assert "fails" not in state["n.example.com"]
    assert "fails" not in state["c.example.com"]
    assert "fails" not in state["s.example.com"]


def _queued(paths: HubPaths, host: str) -> None:
    with store.connect(paths, host) as con:
        store.set_meta(con, "signin", {"state": "needs", "login": True})


def _step(paths: HubPaths, sites: list[dict[str, Any]], c: Calls, day: dt.date):
    return sjob.step(
        paths, _cfg(), day, quiet=False, sites=sites, auto_run=c.run_all,
        opener=c.open, tabs=lambda: set(), home_page=lambda u: "",
        window_open=lambda: True, closer=lambda p: None,
    )  # fmt: skip


def test_the_job_waits_before_trying_a_failing_site_again(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = {"host": HOST, "url": f"https://{HOST}/"}
    _queued(paths, HOST)
    c = Calls()  # every site times out
    _step(paths, [site], c, DAY)
    _step(paths, [site], c, DAY + dt.timedelta(days=1))  # 1 fail: due
    _step(paths, [site], c, DAY + dt.timedelta(days=2))  # 2 fails: waits 2 days
    assert c.auto == [[HOST], [HOST]]
    _step(paths, [site], c, DAY + dt.timedelta(days=3))
    assert c.auto == [[HOST], [HOST], [HOST]]
    saved = json.loads(sjob.state_path(paths).read_text())
    assert saved[HOST]["fails"] == 3


# 5 ------------------------------------------------------------ goal gate
def _advice(paths: HubPaths, rows: dict[str, dict[str, str]]) -> None:
    p = advice.path_of(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"day": DAY.isoformat(), "hosts": rows}))


def test_off_goal_on_firm_evidence_gets_no_sign_in(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sales, meaning = "shop.example.com", "maybe.example.com"
    for h in (sales, meaning):
        _queued(paths, h)
    _advice(
        paths,
        {
            sales: {"verdict": "off-goal", "via": "sales"},
            meaning: {"verdict": "off-goal", "via": "goal"},  # meaning alone
        },
    )
    sites = [{"host": h, "url": f"https://{h}/"} for h in (sales, meaning)]
    c = Calls()
    _step(paths, sites, c, DAY)
    assert c.auto == [[meaning]]


# 4 ----------------------------------------------- --auto by hand = the job
def test_auto_by_hand_picks_the_sites_the_job_picks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A walled site that is not queued (fewer goal pages than the queue's
    bar) is picked by the job; `--auto` said "no site waits" for it."""
    paths = HubPaths(tmp_path)
    walled = "walled.example.com"
    with store.connect(paths, walled) as con:
        con.execute(
            "INSERT INTO pages (url, status) VALUES (?, 'signin')",
            (f"https://{walled}/a",),
        )
        store.set_meta(con, "signin", {"state": "public", "login": True})
    site = {"host": walled, "url": f"https://{walled}/"}
    monkeypatch.setattr(crawl, "candidates", lambda p, **k: [site])
    monkeypatch.setattr(signin, "signed_in", lambda home, host: False)
    monkeypatch.setattr(signin, "storage_signed_in", lambda home, host: False)
    tried: list[list[str]] = []
    monkeypatch.setattr(
        auto,
        "run_all",
        lambda p, sites, *a, **k: (
            tried.append([s["host"] for s in sites])
            or {"sites": {s["host"]: "signed" for s in sites}}
        ),
    )
    monkeypatch.setattr(sclose, "start", lambda p: False)
    args = argparse.Namespace(auto="*", limit=30, allow_new=False, wait=1.0)
    cfg = cfgmod.StudyConfig(site_account=ACC, site_google_auto=True)
    assert cli_site._auto_signin(args, paths, cfg) == 0
    assert tried == [[walled]]


def test_another_account_on_a_site_with_no_sign_in_is_not_opened(
    tmp_path: Path,
) -> None:
    """Still listed in `study site signin`, but never auto-signed or opened:
    the site has no sign-in of its own and no wall (engineering.klarna.com,
    blog.hotstar.com said no-google every run)."""
    paths = HubPaths(tmp_path)
    _index(paths, HOST, login=False)
    site = [{"host": HOST, "url": f"https://{HOST}/"}]
    rows = signin.todo(paths, site, tmp_path, is_signed=lambda h, host: True)
    assert [r["why"] for r in rows] == ["signed in with another account"]
    assert not signin.worth_opening(rows[0], [])
    _index(paths, "login.example.com", login=True)
    site = [{"host": "login.example.com", "url": "https://login.example.com/"}]
    rows = signin.todo(paths, site, tmp_path, is_signed=lambda h, host: True)
    assert signin.worth_opening(rows[0], [])
