# SPDX-License-Identifier: Apache-2.0
"""Automatic sign-in spent on an off-goal site (2026-12-26).

`study site signin --auto` picked one site, buffer.com (a social-media
scheduling SaaS), and timed out on it. Three gaps let it through:

1. the link shortener buff.ly, a never-indexed kind, was approved as a source;
   the alive check saw it "move" to buffer.com and the never check, made on
   the new name, kept it (bit.ly -> bitly.com, i.imgur.com -> imgur.com too);
2. the sign-in advice skipped its sales-site check for any site with a wall
   page and called buffer.com "fits your goal" (its walls: integration pages);
3. a hand `--auto` run left no trace in the job's state, so the job tried the
   same site again and a failure by hand never backed off.
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.commands import cli_site_signin
from workgraph.agents.study.siteindex import alive, crawl, sources, store
from workgraph.agents.study.siteindex import autosignin as auto
from workgraph.agents.study.siteindex import signin_advice as advice
from workgraph.agents.study.siteindex import signin_close as sclose
from workgraph.agents.study.siteindex import signin_job as sjob
from workgraph.agents.study.siteindex import signin_queue as squeue

DAY = dt.date(2026, 12, 26)
SAAS = (
    "<html><head><title>Buffer: Social media management for everyone</title>"
    "</head><body><main>Start your free trial. Pricing. Get a demo. Contact sales."
    "</main></body></html>"
)
TEACHES = (
    "<html><head><title>ByteByteGo | Technical Interview Prep</title></head>"
    "<body><main>Pricing. Buy now. Start your free trial.</main></body></html>"
)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(home=tmp_path)


def _moved(paths: HubPaths, moves: dict[str, str]) -> None:
    alive.save(
        paths,
        {
            old: {"state": "moved", "final": new, "checked": DAY.isoformat()}
            for old, new in moves.items()
        },
    )


# ------------------------------------------------------- 1. shortener leak
def test_a_never_indexed_host_does_not_come_back_under_its_new_name(
    paths: HubPaths,
) -> None:
    for h in ("buff.ly", "i.imgur.com", "old-notes.example.com"):
        sources.set_daily(paths, h)
    _moved(
        paths,
        {
            "buff.ly": "buffer.com",
            "i.imgur.com": "imgur.com",
            "old-notes.example.com": "notes.example.com",
        },
    )
    hosts = {s["host"] for s in crawl.candidates(paths)}
    assert "buffer.com" not in hosts and "imgur.com" not in hosts
    # an ordinary move is still followed
    assert "notes.example.com" in hosts


# ------------------------------------------------- 2. advice on walled sites
def _index(paths: HubPaths, host: str, walls: int, ok: int) -> None:
    with store.connect(paths, host) as con:
        for i in range(walls):
            con.execute(
                "INSERT INTO pages (url, status) VALUES (?, 'signin')",
                (f"https://{host}/w{i}",),
            )
        for i in range(ok):
            con.execute(
                "INSERT INTO pages (url, status) VALUES (?, 'ok')",
                (f"https://{host}/p{i}",),
            )


def _adv(paths: HubPaths, pages: dict[str, str], hosts: list[str]) -> advice.Advisor:
    def fetch(url: str) -> bytes:
        return pages[url.split("/")[2]].encode()

    return advice.Advisor(
        paths,
        sites=[{"host": h, "url": f"https://{h}/"} for h in hosts],
        fetch=fetch,
        judge=None,
        home=paths.home,
        is_signed=lambda h: False,
        titles={},
    )


def test_a_product_site_with_walls_is_not_worth_a_login(paths: HubPaths) -> None:
    _index(paths, "buffer.com", walls=4, ok=35)
    row = _adv(paths, {"buffer.com": SAAS}, ["buffer.com"]).advise("buffer.com")
    assert (row["verdict"], row["via"]) == (advice.OFF, "sales")
    # strong evidence: the job and `signin --auto` leave it out
    advice.save(paths, {"day": DAY.isoformat(), "hosts": {"buffer.com": row}})
    assert advice.off_goal(paths) == {"buffer.com"}


def test_a_course_site_with_walls_still_asks_for_a_login(paths: HubPaths) -> None:
    _index(paths, "bytebytego.com", walls=51, ok=200)
    row = _adv(paths, {"bytebytego.com": TEACHES}, ["bytebytego.com"]).advise(
        "bytebytego.com"
    )
    assert row["verdict"] == advice.SIGN_IN and "51 pages" in row["why"]


def test_a_shop_read_as_another_account_is_not_worth_a_login(paths: HubPaths) -> None:
    shop = SAAS.replace(
        "Buffer: Social media management for everyone", "Online Bookstore: Books"
    )
    _index(paths, "books.example.com", walls=0, ok=2)
    with store.connect(paths, "books.example.com") as con:
        store.set_meta(con, "account", "other")
    row = _adv(paths, {"books.example.com": shop}, ["books.example.com"]).advise(
        "books.example.com"
    )
    assert (row["verdict"], row["via"]) == (advice.OFF, "sales")


def test_a_read_site_without_walls_fetches_no_home_page(paths: HubPaths) -> None:
    """Unchanged: read pages say it is a real site; no fetch is spent."""
    _index(paths, "open.example.com", walls=0, ok=5)

    def fetch(url: str) -> bytes:
        raise AssertionError("no home page fetch for a read site without walls")

    adv = advice.Advisor(
        paths,
        sites=[{"host": "open.example.com", "url": "https://open.example.com/"}],
        fetch=fetch,
        judge=None,
        home=paths.home,
        is_signed=lambda h: False,
        titles={},
    )
    assert adv.advise("open.example.com")["verdict"] == advice.PUBLIC


# ------------------------------------------ 3. a hand run feeds the back-off
def test_remember_counts_failures_and_signed_sites(paths: HubPaths) -> None:
    sjob.remember(paths, {"a.example": "timeout", "b.example": "signed"}, DAY)
    state = sjob._load(paths)
    assert state["a.example"] == {"auto": DAY.isoformat(), "fails": 1}
    assert state["b.example"]["signed"] == DAY.isoformat()
    assert not sjob.auto_due(state["a.example"], DAY)  # not again today
    assert sjob.auto_due(state["a.example"], DAY + dt.timedelta(days=1))
    sjob.remember(paths, {"a.example": "timeout"}, DAY + dt.timedelta(days=1))
    two = sjob._load(paths)["a.example"]
    assert two["fails"] == 2
    assert not sjob.auto_due(two, DAY + dt.timedelta(days=2))  # waits 2 days
    sjob.remember(paths, {"a.example": "needs-you"}, DAY + dt.timedelta(days=3))
    assert sjob._load(paths)["a.example"]["fails"] == 2  # not the site's fault


def test_signin_auto_by_hand_records_its_results(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = {"host": "example.com", "url": "https://example.com/"}
    monkeypatch.setattr(squeue, "worth", lambda p: [])
    monkeypatch.setattr(crawl, "candidates", lambda p: [site])
    monkeypatch.setattr(
        auto, "run_all", lambda *a, **k: {"sites": {"example.com": "timeout"}}
    )
    monkeypatch.setattr(sclose, "start", lambda p: False)
    monkeypatch.setattr(cli_site_signin.clock, "today", lambda: DAY)
    args = argparse.Namespace(auto="example.com", limit=5, allow_new=False, wait=1.0)
    cfg: Any = cfgmod.StudyConfig(site_google_auto=True)
    assert cli_site_signin._auto_signin(args, paths, cfg) == 0
    assert sjob._load(paths)["example.com"] == {"auto": DAY.isoformat(), "fails": 1}


# ----------------------- 4. sites the sign-in step adds are judged before use
class _Adv:
    def __init__(self, rows: dict[str, dict[str, Any]]) -> None:
        self.rows, self.asked = rows, []  # type: list[str]

    def advise(self, host: str) -> dict[str, Any]:
        self.asked.append(host)
        return self.rows[host]


def test_on_goal_judges_a_site_the_advice_never_saw(paths: HubPaths) -> None:
    adv = _Adv(
        {
            "shop.example.com": {"host": "shop.example.com", "verdict": advice.OFF,
                                 "via": "sales", "why": "shop"},
            "learn.example.com": {"host": "learn.example.com",
                                  "verdict": advice.SIGN_IN, "via": "index",
                                  "why": "walls"},
        }
    )  # fmt: skip
    hosts = ["shop.example.com", "learn.example.com"]
    assert sjob.on_goal(paths, hosts, advisor=adv) == ["learn.example.com"]
    saved = advice.load(paths)["hosts"]
    assert saved["shop.example.com"]["todo"] is True
    # answered: the next run asks nothing again
    again = _Adv({})
    assert sjob.on_goal(paths, hosts, advisor=again) == ["learn.example.com"]
    assert again.asked == []


def test_on_goal_stops_judging_when_time_is_up(paths: HubPaths) -> None:
    adv = _Adv({})
    hosts = ["a.example.com"]
    assert (
        sjob.on_goal(paths, hosts, end=0.0, monotonic=lambda: 1.0, advisor=adv) == hosts
    )
    assert adv.asked == []
