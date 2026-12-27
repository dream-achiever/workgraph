# SPDX-License-Identifier: Apache-2.0
"""The goal page audit keeps its progress when the scheduler stops it, and a
site too big for the time left does not hold up the others (2026-12-27: the
doctor was stopped at 900 s while scoring one site again; every site of that
run was lost, 309 of 717 sites had never been audited)."""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import deadline
from workgraph.agents.study.siteindex import audit_days, doctor, frontier, store
from workgraph.agents.study.siteindex import pageaudit as pa

DAY = dt.date(2026, 12, 27)
A, B, C = HOSTS = ["a.example.org", "b.example.org", "c.example.org"]
CFG = SimpleNamespace()


def _quiet(_msg: str) -> None:
    return None


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    paths = HubPaths(home=tmp_path)
    for h in HOSTS:
        with store.connect(paths, h) as con:
            store.set_meta(con, "goal_ver", "old")
    monkeypatch.setattr(frontier, "for_run", lambda paths, cfg, today=None: [])
    return paths


def _saved(paths: HubPaths) -> dict[str, Any]:
    p = doctor.folder(paths) / "page_audit.json"
    got: dict[str, Any] = json.loads(p.read_text())
    return got


def _links(paths: HubPaths, host: str, n: int) -> None:
    with store.connect(paths, host) as con:
        con.executemany(
            "INSERT INTO inventory(url) VALUES (?)",
            [(f"https://{host}/{i}",) for i in range(n)],
        )


def _left(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    monkeypatch.setenv(deadline.DEADLINE_ENV, f"{time.time() + seconds:.0f}")


@pytest.fixture
def new_goal(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The goal is now "new"; returns the sites scored again, in order."""
    scored: list[str] = []
    monkeypatch.setattr(pa, "_context", lambda paths, cfg: (["g"], "new", None))

    def rescore(con: Any, goals: Any, sem: Any = None) -> None:
        scored.append(store.get_meta(con, "host"))
        store.set_meta(con, "goal_ver", "new")

    monkeypatch.setattr(frontier, "rescore", rescore)
    return scored


def test_a_stopped_audit_keeps_the_sites_it_finished(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, n = pa.audit, []

    def audit(con: Any, today: dt.date) -> Any:
        n.append(1)
        if len(n) == 3:
            raise KeyboardInterrupt  # stands for the scheduler's kill
        return real(con, today)

    monkeypatch.setattr(pa, "audit", audit)
    with pytest.raises(KeyboardInterrupt):
        doctor.goal_audit(hub, CFG, {}, DAY, _quiet)
    assert sorted(audit_days.audited(hub)) == [A, B]
    assert _saved(hub)["done"] == [A, B] and _saved(hub)["partial"]
    n.clear()
    n.append(1)
    assert doctor.goal_audit(hub, CFG, {}, DAY, _quiet)  # goes on with C only
    assert len(n) == 2
    got = _saved(hub)
    assert got["done"] == HOSTS and got["audited"] == 3 and not got["partial"]


def test_a_save_that_fails_does_not_stop_the_audit(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("workgraph.state.write_json_atomic", full)
    logs: list[str] = []
    assert pa.run(hub, CFG, DAY, logs.append)["done"] == HOSTS
    assert any("progress not saved" in m for m in logs)


def test_a_site_too_big_for_the_time_left_waits_and_the_others_go_on(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, new_goal: list[str]
) -> None:
    _links(hub, A, 30_000)  # ~60 s
    _left(monkeypatch, audit_days.DUE_MARGIN + 10)
    logs: list[str] = []
    assert doctor.goal_audit(hub, CFG, {}, DAY, logs.append)
    assert new_goal == [B, C] and _saved(hub)["done"] == [B, C]
    assert _saved(hub)["slow"] == {A: 60} and A not in audit_days.audited(hub)
    assert any("too big for the time left" in m and A in m for m in logs)
    # a later run of the day with more time takes it, and only it
    _left(monkeypatch, audit_days.DUE_MARGIN + 500)
    assert audit_days.reopen(hub, CFG, DAY)
    assert doctor.goal_audit(hub, CFG, {}, DAY, _quiet)
    assert new_goal == [B, C, A] and _saved(hub)["slow"] == {}
    assert sorted(audit_days.audited(hub)) == HOSTS


def test_a_site_that_waited_goes_first_the_next_day() -> None:
    seen = {A: {"day": "2026-12-26"}, C: {"day": "2026-12-25"}}
    assert audit_days.order(HOSTS, seen) == [B, C, A]  # as before
    assert audit_days.order(HOSTS, seen, {"slow": {A: 60}}) == [A, B, C]
    assert audit_days.order(HOSTS, seen, {"slow": None}) == [B, C, A]


def test_only_a_big_rescore_under_a_limit_waits(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, new_goal: list[str]
) -> None:
    _links(hub, A, 30_000)
    assert audit_days.too_slow(hub, A, "new") == 0  # typed by hand: no limit
    _left(monkeypatch, 100)
    assert audit_days.too_slow(hub, A, "new") == 60
    assert audit_days.too_slow(hub, B, "new") == 0  # small: never waits
    assert audit_days.too_slow(hub, A, "old") == 0  # nothing to score again
    assert audit_days.too_slow(hub, A, "") == 0  # no goals
    store.db_path(hub, C).write_bytes(b"junk" * 500)
    assert audit_days.too_slow(hub, C, "new") == 0  # the audit names it
    monkeypatch.delenv(deadline.DEADLINE_ENV)
    assert pa.run(hub, CFG, DAY, _quiet)["done"] == HOSTS
