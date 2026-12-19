# SPDX-License-Identifier: Apache-2.0
"""The daemon loop runs hub ticks registered by reference (ADR-0105): the
core watch module names the hub's DaemonTicker without importing it."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph import watch
from workgraph.config import AppConfig, DiscoveryConfig
from workgraph.discovery import ManualGitStateWatch


def _app(tmp_path: Path) -> watch.WatchApp:
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(roots=(tmp_path,), debounce_ms=0, rescan_seconds=60),
    )
    return watch.build_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
        git_watch=ManualGitStateWatch(),
        configure_logs=False,
    )


def test_default_registry_names_the_mode_watch_ticker() -> None:
    assert watch.SIDE_TICKS == ["workgraph.agents.mode_watch:DaemonTicker"]


def test_built_app_runs_the_mode_watch_ticker_as_before(tmp_path: Path) -> None:
    from workgraph.agents.mode_watch import DaemonTicker

    app = _app(tmp_path)
    try:
        assert [type(t) for t in app.side_ticks] == [DaemonTicker]
    finally:
        app.shutdown()


def test_every_registered_factory_is_called_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[str] = []

    def factory() -> object:
        made.append("x")
        return lambda: None

    monkeypatch.setattr(watch, "SIDE_TICKS", ["tests_side_tick:factory"] * 2)
    monkeypatch.setattr(watch, "load_ref", lambda ref: factory)
    app = _app(tmp_path)
    try:
        assert made == ["x", "x"] and len(app.side_ticks) == 2
    finally:
        app.shutdown()


def test_every_default_reference_resolves_to_a_factory() -> None:
    from workgraph.wiring import load_ref

    for ref in watch.SIDE_TICKS:
        assert callable(load_ref(ref)), ref
