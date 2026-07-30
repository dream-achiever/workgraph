# SPDX-License-Identifier: Apache-2.0
"""Tests for the scheduler."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from workgraph.events import EventBus
from workgraph.platform import Clock
from workgraph.scheduler import Scheduler


class FakeClock(Clock):
    def __init__(self, start: datetime) -> None:
        self._now = start
        self._mono = 0.0

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def advance(self, delta: timedelta) -> None:
        self._now = self._now + delta
        self._mono += delta.total_seconds()


def test_tick_fires_and_publishes() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    clock = FakeClock(start)
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe("scheduled.sync", lambda e: seen.append(e.type))
    fired_names: list[str] = []
    sched = Scheduler(
        clock=clock,
        bus=bus,
        on_fire=lambda name, _at: fired_names.append(name),
    )
    sched.schedule(
        "sync",
        timedelta(seconds=10),
        event_type="scheduled.sync",
        start_at=start,
    )
    assert sched.tick(start) == ["sync"]
    assert fired_names == ["sync"]
    assert seen == ["scheduled.sync"]
    assert sched.tick(start) == []
    clock.advance(timedelta(seconds=10))
    assert sched.tick() == ["sync"]


def test_tick_isolates_failing_publish() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    clock = FakeClock(start)
    bus = EventBus()

    def _raise(_event: object) -> None:
        raise RuntimeError("boom")

    bus.subscribe("scheduled.sync", _raise)
    sched = Scheduler(clock=clock, bus=bus)
    sched.schedule(
        "sync",
        timedelta(seconds=10),
        event_type="scheduled.sync",
        start_at=start,
    )

    fired = sched.tick(start)  # must not raise despite the failing subscriber

    assert fired == ["sync"]


def test_unschedule() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    sched = Scheduler(clock=FakeClock(start))
    sched.schedule("x", timedelta(seconds=1), start_at=start)
    sched.unschedule("x")
    assert sched.list_entries() == []
    assert sched.tick(start) == []
