# SPDX-License-Identifier: Apache-2.0
"""Several sites read at the same time in one index run (2026-12-25).

Profiled before: 70% of a crawl was network wait, one site after the other.
``run(parallel=N)`` reads up to N sites at once: never two threads on one
site, each site's requests at least ``pause`` apart, and everything that is
not a network wait still runs one thread at a time (``siteindex_turns``).
Real threads and a fake web with a fixed answer time; no network.
"""

from __future__ import annotations

import itertools
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import run as siteindex_run
from workgraph.agents.study.siteindex import store as siteindex_store
from workgraph.agents.study.siteindex import turns as siteindex_turns

HOSTS = ("a.example", "b.example", "c.example")
PAGES = 3
ANSWER_S = 0.25  # each page takes this long to come back
PAUSE = 0.3


def _page(host: str, i: int) -> bytes:
    body = f"Consistent hashing on {host} page {i}. " * 40
    return (
        f"<html><head><title>{host} {i}</title></head><body><main><h1>Lesson {i}"
        f"</h1><p>{body}</p></main></body></html>"
    ).encode()


class Web:
    """Answers every page after ``ANSWER_S``; records who asked when."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, float, float, int]] = []
        self.inside: dict[str, int] = {}
        self.overlap_same_host = False
        self._lk = threading.Lock()

    def get(self, url: str) -> bytes:
        host = url.split("/")[2]
        with self._lk:
            self.inside[host] = self.inside.get(host, 0) + 1
            if self.inside[host] > 1:
                self.overlap_same_host = True
        start = time.monotonic()
        time.sleep(ANSWER_S)
        end = time.monotonic()
        with self._lk:
            self.inside[host] -= 1
            self.calls.append((host, start, end, threading.get_ident()))
        i = int(url.rstrip("/").rsplit("/", 1)[-1].removeprefix("p") or 0)
        return _page(host, i)


@pytest.fixture
def sites(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    found = [
        {
            "host": h,
            "url": f"https://{h}/",
            "bookmarks": 5,
            "whole": True,
            "seeds": [f"https://{h}/p{i}" for i in range(PAGES)],
        }
        for h in HOSTS
    ]
    monkeypatch.setattr(siteindex_run.crawl, "candidates", lambda p, **k: found)
    monkeypatch.setattr(siteindex_run.crawl.sites, "_robots", lambda *a, **k: None)

    def seed(con: Any, s: dict[str, Any], *a: Any, **k: Any) -> int:
        for u in s["seeds"]:
            siteindex_store.enqueue(con, u, 0, 3.0, "bookmark")
        return len(s["seeds"])

    monkeypatch.setattr(siteindex_run.crawl, "seed", seed)
    return found


def _run(tmp_path: Path, web: Web, parallel: int | None) -> dict[str, Any]:
    return siteindex_run.run(
        HubPaths(tmp_path),
        get=web.get,
        pages=PAGES,
        minutes=2,
        pause=PAUSE,
        signin_first=False,
        parallel=parallel,
    )


def _read(out: dict[str, Any]) -> dict[str, int]:
    return {h: int(out["sites"][h].get("read", 0)) for h in HOSTS}


def _overlaps(calls: list[tuple[str, float, float, int]]) -> bool:
    """Did two different sites wait on the network at the same moment?"""
    return any(
        a[0] != b[0] and a[1] < b[2] and b[1] < a[2]
        for i, a in enumerate(calls)
        for b in calls[i + 1 :]
    )


def test_parallel_reads_the_same_pages_with_waits_overlapping(
    tmp_path: Path, sites: list[dict[str, Any]]
) -> None:
    web = Web()
    out = _run(tmp_path, web, parallel=3)
    assert _read(out) == dict.fromkeys(HOSTS, PAGES)
    assert _overlaps(web.calls)  # different sites waited at once
    assert not web.overlap_same_host  # never two requests on one site at once
    assert len({c[3] for c in web.calls}) == 3  # one thread per site
    for h in HOSTS:  # each site's requests stay a pause apart, start to start
        starts = sorted(c[1] for c in web.calls if c[0] == h)
        assert all(b - a >= PAUSE - 0.01 for a, b in itertools.pairwise(starts))


def test_one_lane_is_one_site_after_the_other_as_before(
    tmp_path: Path, sites: list[dict[str, Any]]
) -> None:
    web = Web()
    out = _run(tmp_path, web, parallel=1)
    assert _read(out) == dict.fromkeys(HOSTS, PAGES)
    assert not _overlaps(web.calls)
    assert {c[3] for c in web.calls} == {threading.get_ident()}  # no thread


def test_default_without_a_config_stays_one_lane(
    tmp_path: Path, sites: list[dict[str, Any]]
) -> None:
    """A run given its own fetcher (tests, tools) reads one site at a time."""
    web = Web()
    _run(tmp_path, web, parallel=None)
    assert not _overlaps(web.calls)


def test_parallel_takes_less_time_than_one_after_the_other(
    tmp_path: Path, sites: list[dict[str, Any]]
) -> None:
    t0 = time.monotonic()
    _run(tmp_path / "one", Web(), parallel=1)
    one = time.monotonic() - t0
    t0 = time.monotonic()
    _run(tmp_path / "three", Web(), parallel=3)
    three = time.monotonic() - t0
    assert three < one * 0.75


def test_turns_off_changes_nothing() -> None:
    t = siteindex_turns.Turns(False)

    def f(x: int) -> int:
        return x + 1

    assert t.outside(f) is f
    assert t.spaced(1.0)(f) is f
    with t.held(), t.away():
        assert not t.holding()


def test_turns_let_go_only_while_waiting() -> None:
    t = siteindex_turns.Turns(True)
    got: list[str] = []

    def other() -> None:
        with t.held():
            got.append("other ran")

    def fetch() -> str:
        th = threading.Thread(target=other)
        th.start()
        th.join(2)  # gets the lock while this thread waits on the network
        return "page"

    with t.held():
        assert t.holding()
        assert t.outside(fetch)() == "page"
        assert t.holding()  # taken back after the wait
    assert got == ["other ran"]


def test_spaced_keeps_one_site_a_pause_apart() -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(round(s, 3))
        now[0] += s

    t = siteindex_turns.Turns(True, sleep=sleep)
    space = t.spaced(1.0, clock=lambda: now[0])
    get, cond = space(lambda u: u), space(lambda u: u)  # one site, two fetchers
    with t.held():
        get("x")
        now[0] += 0.25
        cond("y")  # shares the last start with get
        now[0] += 2.0
        get("z")  # long after: no wait
    assert slept == [0.75]
