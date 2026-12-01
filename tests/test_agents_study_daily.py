# SPDX-License-Identifier: Apache-2.0
"""A new concept every day: carried-over packs and the battery floor."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import policy
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import runner


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _power(monkeypatch: pytest.MonkeyPatch, ac: bool, low: bool, pct: str) -> None:
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(ac, low, pct))


@pytest.mark.parametrize(
    ("ac", "low", "pct", "floor", "expected"),
    [
        (True, False, "10", 50, True),  # mains always
        (False, False, "60", 50, True),  # battery above the floor
        (False, False, "45", 50, False),  # below the floor
        (False, False, "90", 0, False),  # floor 0 = mains only
        (False, True, "90", 50, False),  # Low Power Mode never
        (False, False, "?", 50, False),  # unknown charge
    ],
)
def test_can_write(monkeypatch, ac, low, pct, floor, expected) -> None:  # type: ignore[no-untyped-def]
    _power(monkeypatch, ac, low, pct)
    cfg = cfgmod.StudyConfig(battery_floor=floor)
    assert study_cli.can_write(cfg) is expected


def test_battery_floor_validates_and_round_trips() -> None:
    with pytest.raises(ValueError, match="battery_floor"):
        cfgmod.StudyConfig(battery_floor=101).validate()
    assert cfgmod.StudyConfig(battery_floor=30).to_json()["battery_floor"] == 30


def test_unfinished_pack_from_an_earlier_day_is_adopted(paths: HubPaths) -> None:
    old, today = dt.date(2026, 11, 21), dt.date(2026, 11, 23)
    runner.save_partial(paths, old, {"concept": "KV cache", "role": "ai-engineer"})
    got = runner.adopt_stale_partial(paths, today)
    assert got is not None and got["concept"] == "KV cache"
    assert runner.load_partial(paths, today)["concept"] == "KV cache"  # type: ignore[index]
    assert runner.load_partial(paths, old) is None  # moved, not copied


def test_partial_older_than_a_week_is_ignored(paths: HubPaths) -> None:
    runner.save_partial(paths, dt.date(2026, 11, 1), {"concept": "Old", "role": "lld"})
    assert runner.adopt_stale_partial(paths, dt.date(2026, 11, 23)) is None


def test_no_partial_means_none(paths: HubPaths) -> None:
    assert runner.adopt_stale_partial(paths, dt.date(2026, 11, 23)) is None


@pytest.mark.parametrize(
    ("ac", "low", "pct", "expected"),
    [
        (True, False, "5", True),  # mains always
        (False, False, "5", True),  # any charge: the person takes care of it
        (False, True, "90", False),  # Low Power Mode slows the models: never
    ],
)
def test_model_on_battery_runs_every_model_step_on_battery(  # type: ignore[no-untyped-def]
    monkeypatch, ac, low, pct, expected
) -> None:
    _power(monkeypatch, ac, low, pct)
    cfg = cfgmod.StudyConfig(model_on_battery=True)
    assert study_cli.can_write(cfg) is expected
    assert study_cli.on_mains(cfg) is expected


def test_model_on_battery_is_off_by_default_and_round_trips(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _power(monkeypatch, False, False, "90")
    assert study_cli.on_mains(cfgmod.StudyConfig()) is False  # today's rule kept
    assert study_cli.on_mains() is False
    data = cfgmod.StudyConfig(model_on_battery=True).to_json()
    assert data["model_on_battery"] is True
