# SPDX-License-Identifier: Apache-2.0
"""Phase 0 gaps found by the independent check of 2026-12-27: the daily part
of the site doctor waited for an audit no day could finish, a site no check
could read let issues close, a null result stopped health, and pages without
text counted as indexed."""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import providers
from workgraph.agents.schedule import deadline
from workgraph.agents.study.siteindex import (
    budget,
    doctor,
    frontier,
    goal_index,
    metrics,
    store,
)
from workgraph.agents.study.siteindex import invariants as inv

DAY = dt.date(2026, 12, 14)
HOSTS = ["a.example.org", "b.example.org", "c.example.org"]
LONG = "Paged attention stores the KV cache in fixed-size blocks. " * 20
CFG = SimpleNamespace()


def _page(con: Any, url: str, text: str = LONG, ver: str = "") -> None:
    store.save_page(
        con,
        {"url": url, "title": "KV cache", "text": text, "status": "ok",
         "depth": 2, "fetched": "2026-12-01", "kind": "page"},
    )  # fmt: skip
    con.execute("UPDATE pages SET goal_ver=?, content=0.8 WHERE url=?", (ver, url))
    con.execute(
        "INSERT INTO page_goal(url, goal, content, hub, why) "
        "VALUES (?, 'g', 0.8, 0, '[]')",
        (url,),
    )


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    paths = HubPaths(home=tmp_path)
    for h in HOSTS:
        with store.connect(paths, h) as con:
            _page(con, f"https://{h}/kv")
    monkeypatch.setattr(frontier, "for_run", lambda paths, cfg, today=None: [])
    return paths


def _limit(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    monkeypatch.setenv(deadline.DEADLINE_ENV, f"{time.time() + seconds:.0f}")


def _run(hub: HubPaths, logs: list[str] | None = None) -> dict[str, Any]:
    past = time.monotonic() - 1  # the audit's share is over: one site a run
    out = [] if logs is None else logs
    return doctor.run(hub, CFG, DAY, out.append, deadline=past)


# ------------------------------------------------------------- the daily part
def test_the_daily_part_does_not_wait_for_the_whole_audit(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limit(monkeypatch, 200)  # room for the daily part, not for every audit
    logs: list[str] = []
    first = _run(hub, logs)
    assert first["day"] == DAY.isoformat() and first["page_audit"]["audited"] == 1
    assert inv.load(hub)["full"]  # the whole I1-I5 check ran
    assert (doctor.folder(hub) / "days" / f"{DAY}.json").is_file()
    # the audit goes on over the day's runs; the daily part ran once
    assert _run(hub, logs)["page_audit"]["audited"] == 2
    assert _run(hub, logs)["page_audit"]["audited"] == 3
    assert sum("failed pages on" in m for m in logs) == 1


def test_an_audit_that_dies_does_not_repeat_the_daily_part(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limit(monkeypatch, 200)

    def stopped(*a: Any, **k: Any) -> bool:
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(doctor, "goal_audit", stopped)
        with pytest.raises(KeyboardInterrupt):
            _run(hub)
    state = json.loads((doctor.folder(hub) / "state.json").read_text())
    assert state["day"] == DAY.isoformat()


@pytest.mark.parametrize("why", ["short", "slow before"])
def test_without_the_time_the_audit_goes_first_as_before(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    _limit(monkeypatch, 60 if why == "short" else 200)
    if why == "slow before":
        budget.record(hub, "doctor-daily", 190)
    assert _run(hub).get("day") != DAY.isoformat()
    _run(hub)
    assert _run(hub)["day"] == DAY.isoformat()  # every site audited


def test_by_hand_the_audit_goes_first(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    audit, daily = doctor.goal_audit, doctor.daily
    monkeypatch.setattr(
        doctor, "goal_audit", lambda *a: (order.append("audit"), audit(*a))[1]
    )
    monkeypatch.setattr(
        doctor, "daily", lambda *a: (order.append("daily"), daily(*a))[1]
    )
    doctor.run(hub, CFG, DAY)
    assert order == ["audit", "daily"]


# ---------------------------------------------------------------- invariants
def test_a_site_no_check_can_read_keeps_the_check_from_being_whole(
    hub: HubPaths,
) -> None:
    assert inv.broken(inv.run(hub, None, None, ver="v1"))["I3"]["count"] == 3
    db = store.db_path(hub, HOSTS[0])
    for p in db.parent.glob("graph.db*"):
        p.unlink()
    db.write_bytes(b"not a database" * 100)
    for hosts in (None, [HOSTS[1]]):  # a full check, and a crawl's
        data = inv.run(hub, None, hosts, ver="v2")
        assert data["stale"] == [HOSTS[0]]
        assert providers.live_checks(hub) == set()  # closes no issue


@pytest.mark.parametrize("bad", [None, [], "x"])
def test_a_result_that_is_none_is_out_of_date(hub: HubPaths, bad: Any) -> None:
    inv.run(hub, None, None, ver="v1")
    data = json.loads(inv.path(hub).read_text())
    data["hosts"][HOSTS[0]] = bad
    inv.path(hub).write_text(json.dumps(data))
    found = providers.site_invariants(hub, DAY)
    assert [f.count for f in found] == [2]  # was AttributeError
    assert inv.load(hub)["stale"] == [HOSTS[0]]
    assert providers.live_checks(hub) == set()
    assert inv.run(hub, None, [HOSTS[1]], ver="v1")["stale"] == []  # counted again


@pytest.mark.parametrize("bad", [None, [1], "x"])
def test_hosts_that_are_no_table_are_no_full_check(hub: HubPaths, bad: Any) -> None:
    inv.run(hub, None, None, ver="v1")
    data = json.loads(inv.path(hub).read_text())
    inv.path(hub).write_text(json.dumps({**data, "hosts": bad}))
    assert inv.load(hub)["hosts"] == {}
    assert providers.site_invariants(hub, DAY) == []
    assert providers.live_checks(hub) == set()


# ------------------------------------------------------------ pages, no text
def test_a_page_without_text_is_not_counted_as_indexed(hub: HubPaths) -> None:
    with store.connect(hub, HOSTS[0]) as con:
        _page(con, "https://a.example.org/hub", text="", ver="v1")
        con.execute(
            "INSERT INTO nodes(id, kind, url) VALUES "
            "('p:h', 'course', 'https://a.example.org/hub')"
        )
        row = metrics.row(con, True)
        in_search = con.execute("SELECT COUNT(*) FROM fts").fetchone()[0]
        assert row["indexed"] == in_search == row["goal_indexed"] == 1
        assert row["offgoal_dormant"] == 1 and row["known"] == 2
        assert metrics.row(con, False)["indexed"] == 2  # goal_only off: as before
        assert inv.i3(con, "v2", True)[0] == 1  # the page in search only
        # only the count changes: its outline stays in the graph
        assert goal_index.sync(con) == {"hidden": 0, "back": 0}
        assert con.execute("SELECT COUNT(*) FROM nodes WHERE id='p:h'").fetchone()[0]
