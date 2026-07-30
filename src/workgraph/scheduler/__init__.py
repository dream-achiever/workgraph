# SPDX-License-Identifier: Apache-2.0
"""Interval scheduler and per-repo sync work scheduling."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from workgraph.events import Event, EventBus
from workgraph.log import get_logger
from workgraph.platform import Clock, SystemClock
from workgraph.scheduler.repo_work import RepoWorkScheduler

__all__ = [
    "RepoWorkScheduler",
    "ScheduleCallback",
    "ScheduleEntry",
    "Scheduler",
]

logger = get_logger(__name__)

ScheduleCallback = Callable[[str, datetime], None]


@dataclass(slots=True)
class ScheduleEntry:
    """Named interval schedule."""

    name: str
    interval: timedelta
    next_run: datetime
    event_type: str | None = None


@dataclass
class Scheduler:
    """Deterministic scheduler; drive with :meth:`tick` (no background thread).

    A future daemon loop may call ``tick`` on an interval from config. Tests call
    ``tick`` with a fake clock.
    """

    clock: Clock = field(default_factory=SystemClock)
    bus: EventBus | None = None
    on_fire: ScheduleCallback | None = None
    _entries: dict[str, ScheduleEntry] = field(default_factory=dict)

    def schedule(
        self,
        name: str,
        interval: timedelta,
        *,
        event_type: str | None = None,
        start_at: datetime | None = None,
    ) -> None:
        """Register or replace an interval schedule."""
        if interval.total_seconds() <= 0:
            raise ValueError("interval must be positive")
        first = start_at or (self.clock.now() + interval)
        self._entries[name] = ScheduleEntry(
            name=name,
            interval=interval,
            next_run=first,
            event_type=event_type,
        )
        logger.debug("scheduled %s every %s", name, interval)

    def unschedule(self, name: str) -> None:
        """Remove a schedule if present."""
        self._entries.pop(name, None)

    def list_entries(self) -> list[ScheduleEntry]:
        """Return a snapshot of schedule entries."""
        return list(self._entries.values())

    def tick(self, now: datetime | None = None) -> list[str]:
        """Fire all due schedules; return names that fired."""
        current = now or self.clock.now()
        fired: list[str] = []
        for entry in list(self._entries.values()):
            if current < entry.next_run:
                continue
            fired.append(entry.name)
            if self.on_fire is not None:
                self.on_fire(entry.name, current)
            if self.bus is not None and entry.event_type:
                try:
                    self.bus.publish(
                        Event(
                            type=entry.event_type,
                            payload={"schedule": entry.name, "at": current.isoformat()},
                        )
                    )
                except Exception:
                    logger.exception(
                        "event publish failed for schedule=%s type=%s",
                        entry.name,
                        entry.event_type,
                    )
            # Catch-up: advance by whole intervals to avoid stampede after sleep.
            next_run = entry.next_run + entry.interval
            while next_run <= current:
                next_run += entry.interval
            entry.next_run = next_run
        return fired
