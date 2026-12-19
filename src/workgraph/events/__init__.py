# SPDX-License-Identifier: Apache-2.0
"""In-process synchronous event bus."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import RLock
from typing import Any
from uuid import uuid4

Handler = Callable[["Event"], None]


@dataclass(frozen=True, slots=True)
class Event:
    """Immutable event envelope."""

    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: str = field(default_factory=lambda: str(uuid4()))


class EventBus:
    """Thread-safe in-process pub/sub bus (ADR-0004).

    Handlers run synchronously on the publishing thread. Exceptions from one
    handler are collected and re-raised as :class:`HandlerError` after all
    handlers for the event have been invoked.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._subscribers: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, event_type: str, handler: Handler) -> None:
        """Register ``handler`` for ``event_type`` (``*`` receives all)."""
        with self._lock:
            self._subscribers[event_type].append(handler)

    def unsubscribe(self, event_type: str, handler: Handler) -> None:
        """Remove a previously registered handler if present."""
        with self._lock:
            handlers = self._subscribers.get(event_type)
            if not handlers:
                return
            try:
                handlers.remove(handler)
            except ValueError:
                return

    def publish(self, event: Event) -> None:
        """Dispatch ``event`` to matching subscribers."""
        with self._lock:
            specific = list(self._subscribers.get(event.type, []))
            wildcard = list(self._subscribers.get("*", []))
        errors: list[Exception] = []
        for handler in specific + wildcard:
            try:
                handler(event)
            except Exception as exc:  # noqa: BLE001 - re-raised as HandlerError
                errors.append(exc)
        if errors:
            raise HandlerError(event, errors)


class HandlerError(RuntimeError):
    """One or more event handlers failed."""

    def __init__(self, event: Event, errors: list[Exception]) -> None:
        self.event = event
        self.errors = errors
        super().__init__(
            f"{len(errors)} handler(s) failed for event type {event.type!r}"
        )
