# SPDX-License-Identifier: Apache-2.0
"""No count limit on goal pages (config ``site_goal_limits`` off, the
default): refresh, retries, re-reads, the daily page cap and the one turn a
day per site no longer cap goal pages; off-goal pages keep their caps, and
``site_goal_limits`` on keeps the old behaviour."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_outage as outage
from workgraph.agents.study import siteindex_pageaudit as pa
from workgraph.agents.study import siteindex_refresh as refresh
from workgraph.agents.study import siteindex_run as srun
from workgraph.agents.study import siteindex_store as store

H = "blog.example.com"
B = f"https://{H}"
DAY = dt.date(2026, 12, 17)
OLD = "2026-12-01"


def _goal_page(con: Any, i: int, status: str = "ok", goal: float = 0.8) -> str:
    url = f"{B}/post-{i:03d}"
    store.save_page(
        con,
        {"url": url, "title": f"p{i}", "text": f"Post {i} on sharding. " * 60,
         "status": status, "depth": 2, "fetched": OLD, "kind": "page"},
    )  # fmt: skip
    con.execute(
        "INSERT INTO page_goal(url, goal, content, hub, why) VALUES (?, 'g', ?, 0, '')",
        (url, goal),
    )
    con.execute("UPDATE pages SET content=? WHERE url=?", (goal, url))
    con.execute("INSERT OR REPLACE INTO inventory(url, est) VALUES (?, ?)", (url, goal))
    return url


def test_config_default_is_no_goal_limits(tmp_path: Path) -> None:
    assert cfgmod._from_raw({}).site_goal_limits is False
    paths = HubPaths(home=tmp_path)
    cfgmod.save(paths, cfgmod._from_raw({"site_goal_limits": True}))
    assert cfgmod.load(paths).site_goal_limits is True


def test_weekly_refresh_takes_every_goal_page(tmp_path: Path) -> None:
    n = refresh.PER_SITE + 25
    with store.connect(HubPaths(home=tmp_path), H) as con:
        for i in range(n):
            _goal_page(con, i)
        assert len(refresh.pick(con, DAY)) == refresh.PER_SITE  # the old cap
        assert len(refresh.pick(con, DAY, None)) == n
        store.set_meta(con, refresh.META, {"last": OLD})
        assert refresh.queue(con, H, DAY, goal_unlimited=True) == n


def test_queue_trim_keeps_refresh_rows(tmp_path: Path) -> None:
    with store.connect(HubPaths(home=tmp_path), H) as con:
        for i in range(30):
            store.enqueue(con, _goal_page(con, i), 2, refresh.PRIO, refresh.VIA)
        for i in range(30, 60):
            url = f"{B}/new-{i}"
            con.execute("INSERT INTO inventory(url, est) VALUES (?, 0.9)", (url,))
            store.enqueue(con, url, 2, 0.9, "inventory")
        cut = frontier.trim(con, cap=10)
        vias = [r[0] for r in con.execute("SELECT via FROM queue")]
    assert cut == 20  # new links beyond the cap wait in the inventory (refill)
    assert vias.count(refresh.VIA) == 30  # re-reads of kept pages stay


def test_re_reads_do_not_use_up_the_queue_cap(tmp_path: Path) -> None:
    """30 re-reads and a cap of 10: unread pages still get their 10 places."""
    with store.connect(HubPaths(home=tmp_path), H) as con:
        for i in range(30):
            store.enqueue(con, _goal_page(con, i), 2, refresh.PRIO, refresh.VIA)
        for i in range(30, 60):
            con.execute(
                "INSERT INTO inventory(url, est) VALUES (?, 0.9)", (f"{B}/new-{i}",)
            )
        assert frontier.refill(con, [], cap=10) == 10
        assert frontier.refill(con, [], cap=10) == 0


@pytest.mark.parametrize("retry", [outage.retry_failed, outage.retry_blocked])
def test_retries_queue_every_due_goal_page(tmp_path: Path, retry: Any) -> None:
    status = "network" if retry is outage.retry_failed else "blocked"
    n = outage.HEALING_PER_RUN + 10
    with store.connect(HubPaths(home=tmp_path), H) as con:
        _goal_page(con, 999)  # a readable page: the site is not empty
        for i in range(n):
            _goal_page(con, i, status=status)
        for i in range(n, n + 50):  # off-goal pages keep the cap
            _goal_page(con, i, status=status, goal=0.0)
        con.execute("DELETE FROM inventory WHERE est<0.1")
        capped = retry(con, DAY)
        con.execute("DELETE FROM queue")
        store.set_meta(con, outage.FAILED_META, {})
        store.set_meta(con, outage.BLOCKED_META, {})
        free = retry(con, DAY, True)
    assert capped < n
    assert free >= n  # every goal page that is due


def _ran(paths: HubPaths, stopped: str, prio: float) -> None:
    with store.connect(paths, H) as con:
        store.set_meta(con, "last_run", {"day": DAY.isoformat(), "stopped": stopped})
        store.enqueue(con, f"{B}/next", 2, prio, "inventory")


def test_a_site_out_of_time_with_goal_pages_left_runs_again(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _ran(paths, crawl.OUT_OF_TIME, 0.9)
    assert srun._more_goal(paths, H, DAY)
    assert not srun._more_goal(paths, H, DAY + dt.timedelta(days=1))


@pytest.mark.parametrize(
    ("stopped", "prio"),
    [
        ("every relevant page listed is read", 0.9),
        ("off-goal budget 30 reached", 0.9),
        (crawl.OUT_OF_TIME, 0.3),  # only off-goal links left
    ],
)
def test_other_stops_wait_for_tomorrow(
    tmp_path: Path, stopped: str, prio: float
) -> None:
    paths = HubPaths(home=tmp_path)
    _ran(paths, stopped, prio)
    assert not srun._more_goal(paths, H, DAY)


def _job(tmp_path: Path, monkeypatch: Any, **cfg: Any) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def fake_run(paths: HubPaths, **kw: Any) -> dict[str, Any]:
        seen.update(kw)
        return {"stopped": ""}

    monkeypatch.setattr(srun, "run", fake_run)
    monkeypatch.setattr(srun, "_read_today", lambda p, d: 10_000)
    monkeypatch.setattr(srun, "review_step", lambda p, log: {})
    monkeypatch.setattr(srun, "_left", lambda: None)
    conf = SimpleNamespace(
        site_pages_per_day=2000, site_doctor=False, site_sources_auto=False,
        site_keep_awake=False, site_signin_job=False, site_signin_advice=False,
        **cfg,
    )  # fmt: skip
    out = srun.job(HubPaths(home=tmp_path), online=True, today=DAY, cfg=conf)
    return {"out": out, "kw": seen}


def test_daily_page_cap_no_longer_stops_goal_pages(
    tmp_path: Path, monkeypatch: Any
) -> None:
    free = _job(tmp_path, monkeypatch, site_goal_limits=False)
    assert free["kw"]["goal_unlimited"] is True
    assert free["out"].get("stopped") != "daily limit"
    capped = _job(tmp_path, monkeypatch, site_goal_limits=True)
    assert capped["out"]["stopped"] == "daily limit"  # the old behaviour


def test_reader_rereads_every_stale_goal_page(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        for i in range(30):
            _goal_page(con, i)
    got = pa.run(
        paths,
        SimpleNamespace(site_reread_per_day=5, site_goal_limits=False),
        DAY,
        lambda m: None,
    )
    assert got["reader"] == {"queued": 30, "left": 0}


def test_listed_goal_addresses_outside_the_queue_are_counted(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_inventory as inv

    with store.connect(HubPaths(home=tmp_path), H) as con:
        _goal_page(con, 1)  # read already
        for i, est in ((2, 0.9), (3, 0.6), (4, 0.2)):
            con.execute(
                "INSERT INTO inventory(url, est) VALUES (?, ?)", (f"{B}/n-{i}", est)
            )
        store.enqueue(con, f"{B}/n-2", 2, 0.9, "inventory")
        assert inv.waiting(con, pa.RELEVANT) == 1  # n-3 only
