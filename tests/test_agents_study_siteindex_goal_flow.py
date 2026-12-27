# SPDX-License-Identifier: Apache-2.0
"""Why the goal share moves with no page read (siteindex.goal_flow), and
invariant results that are out of date (2026-12-27).

Live: the goal share read 35.1%, 51.8% and 45.2% within a day while a few
thousand pages were read; I3 was reported as 18,627 pages when a direct count
found 29,763, since most sites had been checked for an older goal version."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.siteindex import frontier, metrics, query, store
from workgraph.agents.study.siteindex import goal as gm
from workgraph.agents.study.siteindex import invariants as inv

A, B, C = "a.example.org", "b.example.org", "c.example.org"
LONG = "consistent hashing and replication explained " * 60


def _page(con: Any, url: str, ver: str, goal: float = 0.9) -> None:
    store.save_page(
        con,
        {"url": url, "title": "Consistent hashing", "text": LONG, "status": "ok",
         "depth": 1, "fetched": "2026-12-20", "kind": "page"},
    )  # fmt: skip
    con.execute("UPDATE pages SET goal_ver=?, content=? WHERE url=?", (ver, goal, url))
    con.execute(
        "INSERT OR REPLACE INTO page_goal(url, goal, content, hub, why) "
        "VALUES (?, 'g', ?, 0, '[]')",
        (url, goal),
    )


def _sites(paths: HubPaths, ver: str) -> None:
    for h in (A, B, C):
        with store.connect(paths, h) as con:
            _page(con, f"https://{h}/x", ver)


def _age(paths: HubPaths, host: str, seconds: float) -> None:
    """The index was last written ``seconds`` ago."""
    at = time.time() - seconds
    os.utime(store.db_path(paths, host), (at, at))


# ------------------------------------------------- invariants out of date
def test_a_goal_change_recounts_the_sites_checked_for_the_old_goal(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _sites(paths, "v1")
    assert inv.broken(inv.run(paths, None, None, ver="v1")) == {}
    # the goal changes; the next site run reads only A
    data = inv.run(paths, None, [A], ver="v2")
    assert inv.broken(data)["I3"]["count"] == 3  # was 1: B and C kept their 0
    assert data["stale"] == [] and {v["ver"] for v in data["hosts"].values()} == {"v2"}


def test_a_result_out_of_date_is_never_summed_and_never_closes_an_issue(
    tmp_path: Path,
) -> None:
    from workgraph.agents.health import providers

    paths = HubPaths(tmp_path)
    _sites(paths, "v1")
    inv.run(paths, None, None, ver="v0")  # every page is old: I3 = 3
    assert providers.live_checks(paths) == {providers.INVARIANT}
    data = inv.run(paths, None, [A], ver="v1", recount_s=0)  # no time to recount
    assert data["stale"] == [B, C]
    assert inv.broken(data) == {}  # B and C: not 2 pages of the current goal
    assert "2 sites out of date" in inv.stale_text(data)
    assert providers.live_checks(paths) == set()  # nothing closes on this
    data = inv.run(paths, None, [A], ver="v1")
    assert data["stale"] == [] and inv.broken(data) == {}
    assert providers.live_checks(paths) == {providers.INVARIANT}


def test_results_saved_before_the_version_was_kept_are_out_of_date(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _sites(paths, "v1")
    data = inv.run(paths, None, None, ver="v1")
    for got in data["hosts"].values():
        del got["ver"]
    inv.path(paths).write_text(json.dumps(data))
    assert set(inv.out_of_date(paths, inv.load(paths))) == {A, B, C}


def test_an_index_written_since_its_check_is_counted_again(tmp_path: Path) -> None:
    """The daily goal audit and the hourly repair score a site again without
    a check of their own: its saved I3 stayed as it was."""
    paths = HubPaths(tmp_path)
    _sites(paths, "v1")
    for h in (A, B, C):
        _age(paths, h, 60)
    data = inv.run(paths, None, None, ver="v1")
    assert inv.out_of_date(paths, data) == []
    with store.connect(paths, B) as con:
        con.execute("UPDATE pages SET goal_ver='v0'")
    _age(paths, B, -1)
    assert inv.out_of_date(paths, data) == [B]
    assert inv.broken(inv.run(paths, None, [A], ver="v1"))["I3"]["count"] == 1


def test_a_run_keeps_what_another_run_saved_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The crawl and the doctor check at the same time: the later save must
    not bring back the file as it was when it started."""
    paths = HubPaths(tmp_path)
    _sites(paths, "v1")
    inv.run(paths, None, None, ver="v1")
    real, once = inv.site, []

    def site(con: Any, *a: Any, **k: Any) -> dict[str, Any]:
        if not once:
            once.append(1)
            inv._update(paths, {"full": "2030-01-01T00:00:00", "totals": {"x": 1}})
        return real(con, *a, **k)

    monkeypatch.setattr(inv, "site", site)
    data = inv.run(paths, None, [A], ver="v1")
    assert data["full"] == "2030-01-01T00:00:00" and data["totals"] == {"x": 1}


# ------------------------------------------------------- the goal share
def _goal() -> gm.Goal:
    return gm.from_text("g", "consistent hashing, replication")


def _listed(con: Any, n: int, est: float = 0.9) -> None:
    con.executemany(
        "INSERT INTO inventory(url, anchor, area, est, depth) VALUES (?,?,'/p',?,1)",
        [(f"https://{A}/p{i}", "Consistent hashing", est) for i in range(n)],
    )


def _snapshot(paths: HubPaths) -> dict[str, dict[str, Any]]:
    return {r["host"]: dict(r) for r in query.status(paths)}


def _full(paths: HubPaths) -> gm.Goal:
    """A scored site whose list holds more goal links than its queue keeps."""
    goal = _goal()
    with store.connect(paths, A) as con:
        _page(con, f"https://{A}/x", "old")
        _listed(con, frontier.QUEUE_CAP + 40)
        frontier.Frontier([goal], lambda u: True).start(con, lambda m: None)
    return goal


def test_the_queue_limit_moves_the_share_and_is_named_as_the_cause(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study.siteindex import goal_flow

    paths = HubPaths(tmp_path)
    goal = _full(paths)
    (row,) = query.status(paths)
    assert (row["goal_unread"], row["goal_listed"]) == (frontier.QUEUE_CAP, 40)
    before = _snapshot(paths)
    with store.connect(paths, A) as con:  # what the audit and repair do
        frontier.rescore(con, [goal])
    (row,) = rows = query.status(paths)
    assert (row["goal_unread"], row["goal_listed"]) == (frontier.QUEUE_CAP + 40, 0)
    got = goal_flow.since(rows, before)
    assert got[goal_flow.LINKS] == 40 and got["crawl"] == [0, 0]
    before = _snapshot(paths)
    with store.connect(paths, A) as con:  # the site's next crawl starts
        frontier.Frontier([goal], lambda u: True).start(con, lambda m: None)
    got = goal_flow.since(query.status(paths), before)
    assert got[goal_flow.CAP] == -40 and got["crawl"] == [0, 0]
    text = goal_flow.line(got, "2026-12-26")
    assert "queue limit -40 links" in text and "crawl +0 pages, +0 links" in text


def test_the_split_adds_up_with_pages_read_and_sites_added_or_removed(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study.siteindex import goal_flow

    paths = HubPaths(tmp_path)
    goal = _full(paths)
    with store.connect(paths, B) as con:
        _page(con, f"https://{B}/x", "v1")
    before = _snapshot(paths)
    with store.connect(paths, A) as con:  # one goal page read, one link found
        con.execute("DELETE FROM queue WHERE url=?", (f"https://{A}/p0",))
        _page(con, f"https://{A}/p0", "v1")
        store.enqueue(con, f"https://{A}/new1", 1, 0.9, "link")
        store.enqueue(con, f"https://{A}/new2", 1, 0.9, "link")
        frontier.rescore(con, [goal])
    with store.connect(paths, C) as con:
        _page(con, f"https://{C}/x", "v1")
        store.enqueue(con, f"https://{C}/y", 1, 0.9, "link")
    rows = [r for r in query.status(paths) if r["host"] != B]
    got = goal_flow.since(rows, before)
    assert got["added"] == [1, 1, 1] and got["removed"] == [1, -1, 0]
    assert got["crawl"] == [1, 1]
    for i, key in enumerate(("goal_indexed", "goal_unread")):
        moved = got["now"][key] - got["was"][key]
        parts = got["added"][i + 1] + got["removed"][i + 1] + got["crawl"][i]
        parts += got[goal_flow.PAGES] if i == 0 else (
            got[goal_flow.LINKS] + got[goal_flow.CAP]
        )  # fmt: skip
        assert moved == parts


def test_a_snapshot_from_before_the_counters_is_said_not_guessed(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study.siteindex import goal_flow

    paths = HubPaths(tmp_path)
    _full(paths)
    old = {A: {"goal_indexed": 5, "goal_unread": 9}}
    got = goal_flow.since(query.status(paths), old)
    assert got["crawl"] == [0, 0] and got["untraced"][0] == 1
    assert "not traced yet" in goal_flow.line(got, "2026-12-26")


def test_status_prints_the_split_and_the_links_outside_the_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    import argparse
    import datetime as dt

    from workgraph.agents.study import cli_site
    from workgraph.agents.study.siteindex import doctor

    paths = HubPaths(tmp_path)
    goal = _full(paths)
    doctor.snapshot(paths, dt.date(2026, 12, 26).isoformat())
    with store.connect(paths, A) as con:
        frontier.rescore(con, [goal])
        frontier.trim(con, cap=10)
    monkeypatch.setattr(frontier, "for_run", lambda *a, **k: [])
    monkeypatch.setattr(gm, "warning", lambda *a: "")
    ns = argparse.Namespace(no_audit=True, days=0)
    assert cli_site._status(ns, paths, cfgmod.StudyConfig()) == 0
    out = capsys.readouterr().out
    assert "since the doctor's snapshot of 2026-12-26" in out
    assert "scored again +0 pages, +40 links" in out
    left = frontier.QUEUE_CAP + 40 - 10
    assert f"{left} more goal links wait in the site lists" in out
    share = metrics.goal_pct(1, frontier.QUEUE_CAP + 40)
    assert f"with them: {share}%" in out


def test_ok_runs_never_close_an_issue_whose_sites_wait_for_a_count(
    tmp_path: Path,
) -> None:
    """2026-12-27: I4 closed on "3 ok runs since" while its site was out of
    date and its page still bad. Only a whole check closes it."""
    import datetime as dt

    from workgraph.agents.health import issues, providers

    paths = HubPaths(tmp_path)
    _sites(paths, "v1")
    with store.connect(paths, C) as con:
        con.execute("UPDATE pages SET title='404 Not Found', text='page not found'")
    inv.run(paths, None, None, ver="v1")
    now = dt.datetime.now().replace(microsecond=0)
    ledger: dict[str, Any] = {}

    def health(at: dt.datetime) -> str:
        found = [
            f for f in providers.site_invariants(paths, now.date()) if "I4" in f.text
        ]
        for f in found:
            f.first = f.last = at
        issues.update(ledger, found, at, ok_runs={"study-sites": oks},
                      live=providers.live_checks(paths))  # fmt: skip
        (e,) = ledger.values()
        return str(e.state)

    oks: list[dt.datetime] = []
    assert health(now) == "open"
    data = inv.run(paths, None, [A], ver="v2", recount_s=0)
    assert C in data["stale"] and "I4" not in inv.broken(data)
    oks = [now + dt.timedelta(minutes=m) for m in (10, 20, 30, 40)]
    assert health(now + dt.timedelta(hours=1)) == "open"
    assert health(now + dt.timedelta(days=issues.QUIET_DAYS + 1)) == "open"
    with store.connect(paths, C) as con:  # the page is healed and counted
        con.execute("UPDATE pages SET title='Consistent hashing', text=?", (LONG,))
    inv.run(paths, None, None, ver="v2")
    assert health(now + dt.timedelta(days=9)) == "quiet"
