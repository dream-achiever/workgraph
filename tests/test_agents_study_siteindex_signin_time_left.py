# SPDX-License-Identifier: Apache-2.0
"""The scheduled sign-in step checks the time left in each of its parts
(``siteindex_signin_job.step``, ``signin.todo(deadline=...)``).

Before: the job checked the time once, before the step. The step then
scanned every candidate (2658 sites, each reading all 9 browser cookie
stores), with no deadline, and `study-sites` was killed at 900 s four times
on 2026-12-24/25, stuck in ``signin.todo``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex import DAY
from test_agents_study_siteindex_online import Calls, _cfg
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import crawl, signin, store
from workgraph.agents.study.siteindex import signin_job as sjob

WALLED = [f"w{i}.example.com" for i in range(3)]  # indexed, a page behind a wall
UNKNOWN = [f"u{i}.example.com" for i in range(50)]  # candidates with no index yet
SITES = [{"host": h, "url": f"https://{h}/"} for h in (*WALLED, *UNKNOWN)]


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def checked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Hosts whose browser cookies were read."""
    seen: list[str] = []
    monkeypatch.setattr(crawl, "candidates", lambda paths, **k: list(SITES))

    def signed_in(home: Path, host: str) -> bool:
        seen.append(host)
        return False

    monkeypatch.setattr(signin, "signed_in", signed_in)
    monkeypatch.setattr(signin, "storage_signed_in", lambda home, host: False)
    return seen


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    p = HubPaths(tmp_path)
    for host in WALLED:
        with store.connect(p, host) as con:
            con.execute(
                "INSERT INTO pages (url, status) VALUES (?, 'signin')",
                (f"https://{host}/p",),
            )
    return p


def _step(
    paths: HubPaths, c: Calls, left: float | None, clock: Clock | None = None
) -> dict[str, Any]:
    return sjob.step(
        paths,
        _cfg(),
        DAY,
        quiet=False,
        hosts=[],
        auto_run=c.run_all,
        opener=c.open,
        tabs=lambda: set(),
        home_page=lambda url: "",
        window_open=lambda: True,
        seconds_left=lambda: left,
        monotonic=clock or Clock(),
    )


def test_todo_stops_at_its_deadline(paths: HubPaths, checked: list[str]) -> None:
    clock = Clock()

    def slow(home: Path, host: str) -> bool:
        clock.t += 10.0  # each site's cookie check takes 10 s
        return False

    rows = signin.todo(
        paths, SITES, Path.home(), len(SITES), slow, deadline=1025.0, clock=clock
    )
    assert len(rows) == 3  # 1000, 1010, 1020: the fourth starts past the deadline


def test_todo_without_a_deadline_scans_every_site(
    paths: HubPaths, checked: list[str]
) -> None:
    assert len(signin.todo(paths, SITES, Path.home(), len(SITES))) == len(SITES)


def test_step_scans_only_sites_with_an_index_or_in_the_queue(
    paths: HubPaths, checked: list[str]
) -> None:
    """A wall or another account is seen only in a site's index: a site with
    none can never be opened, so its cookies are not read (2240 of 2658)."""
    c = Calls()
    out = _step(paths, c, left=None)
    # the sign-in advice also checks the sites it judges (signin_job.on_goal):
    # the same walled sites, never one without an index
    assert sorted(set(checked)) == WALLED
    assert sorted(out["opened"]) == WALLED  # the same sites as before


def test_step_with_plenty_of_time_behaves_as_typed_by_hand(
    paths: HubPaths, checked: list[str]
) -> None:
    c = Calls()
    out = _step(paths, c, left=900.0)
    assert c.auto == [WALLED] and sorted(out["opened"]) == WALLED


def test_auto_signin_takes_only_the_sites_that_fit(
    paths: HubPaths, checked: list[str]
) -> None:
    # 210 s left, 30 s stop margin: browser start 60 s + 2 sites x 60 s
    c = Calls()
    _step(paths, c, left=210.0)
    assert c.auto == [WALLED[:2]]
    # the third is not marked tried today: the next run signs in there
    assert sjob._load(paths).get(WALLED[2], {}).get("auto") is None


def test_no_time_for_the_scan_leaves_it_to_the_next_run(
    paths: HubPaths, checked: list[str]
) -> None:
    # 100 s minus the margin leaves no room for a scan and one sign-in
    c, lines = Calls(), []
    out = sjob.step(
        paths,
        _cfg(),
        DAY,
        log=lines.append,
        quiet=False,
        hosts=[],
        auto_run=c.run_all,
        opener=c.open,
        tabs=lambda: set(),
        home_page=lambda url: "",
        window_open=lambda: True,
        seconds_left=lambda: 100.0,
        monotonic=Clock(),
    )
    assert out == {} and checked == [] and c.auto == []
    assert any("time ran out while checking" in m for m in lines)


def test_no_time_for_one_site_waits_for_the_next_run(paths: HubPaths) -> None:
    """Queued sites (no scan): 100 s left is under one site's sign-in."""
    c, lines = Calls(), []
    out = sjob.step(
        paths,
        _cfg(),
        DAY,
        log=lines.append,
        quiet=False,
        sites=SITES,
        hosts=WALLED,
        auto_run=c.run_all,
        opener=lambda *a, **k: "",
        tabs=lambda: set(),
        home_page=lambda url: "",
        window_open=lambda: True,
        seconds_left=lambda: 100.0,
        monotonic=Clock(),
    )
    assert c.auto == [] and out["auto"] == {}
    assert any("automatic sign-in waits for the next run" in m for m in lines)


def test_no_pages_open_once_time_is_up(paths: HubPaths, checked: list[str]) -> None:
    clock = Clock()
    c = Calls()

    def run_all(*a: Any, **k: Any) -> dict[str, Any]:
        clock.t += 500.0  # automatic sign-in used the rest of the run
        return c.run_all(*a, **k)

    out = sjob.step(
        paths,
        _cfg(),
        DAY,
        quiet=False,
        hosts=[],
        auto_run=run_all,
        opener=c.open,
        tabs=lambda: set(),
        home_page=lambda url: "",
        window_open=lambda: True,
        seconds_left=lambda: 400.0,
        monotonic=clock,
    )
    assert c.auto == [WALLED] and out["opened"] == [] and c.opened == []
