# SPDX-License-Identifier: Apache-2.0
"""Several sites read at the same time in one index run (2026-12-25).

Profiled on the real index (one site, 71 pages, 155 s): 70% of a crawl was
waiting on the network (TLS handshake 24 s, TCP connect 21 s, the answer
65 s) with the processor idle, one site after the other. Reading a few sites
at once fills that wait without asking any one site for more.

How it stays safe and polite:

- ``Turns``: one lock for the run. A site's thread holds it while it runs
  Python code (scoring, the index, the shared JSON files the crawl rewrites)
  and lets go only while it waits on the network (``outside``). So nothing
  that was single-threaded before runs at the same time now; only the
  waiting overlaps.
- ``spaced``: one site's requests start at least ``pause`` seconds apart,
  counted start to start, the same as the crawl's own pause. A site is read
  by one thread only, so no site gets more requests per minute than before.
- The study browser is used by one thread at a time (``Renderer.lock``).

``Turns(False)`` (``site_parallel_sites`` 1) changes nothing: every wrapper
returns what it is given.
"""

from __future__ import annotations

import contextlib
import functools
import threading
import time
from collections.abc import Callable, Generator
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])


class Turns:
    """The run's one lock; ``on`` False: no lock, wrappers do nothing."""

    def __init__(self, on: bool, sleep: Callable[[float], None] = time.sleep) -> None:
        self.on = on
        self._lock = threading.Lock()
        self._me = threading.local()
        self.sleep = sleep

    def holding(self) -> bool:
        return bool(getattr(self._me, "held", False))

    @contextlib.contextmanager
    def held(self) -> Generator[None]:
        """Hold the lock for the block (no-op when off or already held)."""
        if not self.on or self.holding():
            yield
            return
        self._lock.acquire()
        self._me.held = True
        try:
            yield
        finally:
            self._me.held = False
            self._lock.release()

    @contextlib.contextmanager
    def away(self) -> Generator[None]:
        """Let go of the lock for the block (network wait, sleep)."""
        if not self.on or not self.holding():
            yield
            return
        self._me.held = False
        self._lock.release()
        try:
            yield
        finally:
            self._lock.acquire()
            self._me.held = True

    def outside(self, fn: F) -> F:
        """``fn`` run without the lock (it only waits on the network)."""
        if not self.on:
            return fn

        @functools.wraps(fn)
        def call(*a: Any, **k: Any) -> Any:
            with self.away():
                return fn(*a, **k)

        return call  # type: ignore[return-value]

    def spaced(self, pause: float, clock: Callable[[], float] = time.monotonic) -> Any:
        """A wrapper for one site's fetch functions: each request starts at
        least ``pause`` seconds after that site's previous one, and the wait
        and the request happen without the lock. Wrap every fetch of a site
        with the same returned wrapper (they share the last start)."""
        last: list[float] = []

        def wrap(fn: F) -> F:
            if not self.on:
                return fn

            @functools.wraps(fn)
            def call(*a: Any, **k: Any) -> Any:
                with self.away():
                    if last and (wait := pause - (clock() - last[0])) > 0:
                        self.sleep(wait)
                    last[:] = [clock()]
                    return fn(*a, **k)

            return call  # type: ignore[return-value]

        return wrap
