# SPDX-License-Identifier: Apache-2.0
"""A slow response body never holds the study job (``feeds.read_body``).

The scheduled ``study tick`` hung 45 min (exit 124) three runs in a row on
2026-12-11: one page fetch stayed on a server that kept sending a few bytes
inside the per-read timeout, so the 3 MB cap was never reached either.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator

import pytest

from workgraph.agents.study import bookmarks_readers as rd
from workgraph.agents.study import feeds, siteindex_http


class Chunks:
    """A response with ``read1`` that hands out ``parts`` one per call."""

    def __init__(self, parts: list[bytes]) -> None:
        self.parts = list(parts)
        self.calls = 0

    def read1(self, n: int) -> bytes:
        self.calls += 1
        return self.parts.pop(0)[:n] if self.parts else b""


def test_slow_body_raises_timeout_which_is_an_oserror() -> None:
    now = [0.0]

    def clock() -> float:
        now[0] += 10.0  # every chunk arrives 10 s after the last
        return now[0]

    resp = Chunks([b"x"] * 100)
    with pytest.raises(TimeoutError) as err:
        feeds.read_body(resp, 1_000, total_s=60.0, clock=clock)
    assert isinstance(err.value, OSError)  # callers: "network, try again later"
    assert resp.calls < 10


def test_fast_body_is_joined_up_to_the_limit_and_stops_at_eof() -> None:
    assert feeds.read_body(Chunks([b"ab", b"cd", b"ef"]), 100) == b"abcdef"
    assert feeds.read_body(Chunks([b"abcdef"] * 5), 4) == b"abcd"


def test_response_without_read1_is_read_in_one_call_as_before() -> None:
    class Old:
        def read(self, n: int) -> bytes:
            return b"ok"  # never empty: a loop would never end

    assert feeds.read_body(Old(), 10) == b"ok"


@pytest.fixture
def trickle(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A real HTTP server that sends one body byte every 0.1 s, forever."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            srv.settimeout(0.2)
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            with conn:
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
                try:
                    while not stop.is_set():
                        conn.sendall(b"a")
                        time.sleep(0.1)
                except OSError:
                    pass

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    monkeypatch.setattr(feeds, "public_url", lambda u: u)
    # read_body's default was bound at definition: patch the function default
    monkeypatch.setattr(feeds.read_body, "__defaults__", (1.0, time.monotonic))
    yield f"http://127.0.0.1:{srv.getsockname()[1]}/page"
    stop.set()
    t.join(2)
    srv.close()


def test_fetch_gives_up_on_a_trickling_server(trickle: str) -> None:
    started = time.monotonic()
    with pytest.raises(OSError):
        feeds.fetch(trickle)
    assert time.monotonic() - started < 5  # before: until the job's 45 min


def test_site_index_get_gives_up_on_a_trickling_server(trickle: str) -> None:
    started = time.monotonic()
    with pytest.raises(OSError):
        siteindex_http.get(trickle)
    assert time.monotonic() - started < 5


def test_bookmark_read_reports_a_slow_page_as_network(trickle: str) -> None:
    with pytest.raises(rd.ReadError) as err:
        rd.read(trickle, feeds.fetch)
    assert err.value.reason == "network"  # retried later, never a crash


def test_scheduled_bookmark_step_goes_on_when_its_work_never_ends(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pathlib import Path

    from workgraph.agents.context import HubPaths
    from workgraph.agents.study import cli
    from workgraph.agents.study import config as cfgmod

    paths = HubPaths(Path(str(tmp_path)))
    cfg = cfgmod.load(paths)
    logs: list[str] = []
    monkeypatch.setattr(cli, "_log", logs.append)
    release = threading.Event()
    started = time.monotonic()
    cli._bookmarks_step(paths, cfg, limit=0.5, work=lambda p, c: release.wait(30))
    assert time.monotonic() - started < 3  # before: the whole 45-min job limit
    assert logs and "going on" in logs[0]
    # the stuck thread's own line is logged, not a guess at "the network"
    assert "release.wait(30)" in logs[1] and "network" not in logs[0]
    release.set()

    done: list[int] = []
    logs.clear()
    cli._bookmarks_step(paths, cfg, limit=5, work=lambda p, c: done.append(1))
    assert done == [1] and logs == []  # a normal slice: no message, as before
