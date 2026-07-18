# SPDX-License-Identifier: Apache-2.0
"""Tests for the event bus."""

from __future__ import annotations

import pytest

from workgraph.events import Event, EventBus, HandlerError


def test_publish_to_subscribers() -> None:
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe("ping", lambda e: seen.append(e.type))
    bus.subscribe("*", lambda e: seen.append("wild"))
    bus.publish(Event(type="ping"))
    assert seen == ["ping", "wild"]


def test_unsubscribe() -> None:
    bus = EventBus()
    seen: list[str] = []

    def handler(event: Event) -> None:
        seen.append(event.type)

    bus.subscribe("x", handler)
    bus.unsubscribe("x", handler)
    bus.publish(Event(type="x"))
    assert seen == []


def test_handler_errors_aggregated() -> None:
    bus = EventBus()

    def bad(_event: Event) -> None:
        raise RuntimeError("boom")

    bus.subscribe("x", bad)
    bus.subscribe("x", lambda _e: None)
    with pytest.raises(HandlerError) as excinfo:
        bus.publish(Event(type="x"))
    assert len(excinfo.value.errors) == 1
