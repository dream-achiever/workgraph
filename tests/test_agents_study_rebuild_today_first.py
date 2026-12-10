# SPDX-License-Identifier: Apache-2.0
"""Study rebuild: an earlier day waits while today's pack is not written yet,
so a long rebuild cannot leave the day without a pack (2026-12-08)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli_rebuild, runner
from workgraph.agents.study import config as cfgmod


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _today_pack(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    day = cfg.study_day(dt.datetime.now())
    d = runner.packs_dir(paths) / f"{day.isoformat()}-x"
    d.mkdir(parents=True)
    (d / "pack.json").write_text(json.dumps({"concept": "x", "title": "x"}))


def test_rebuild_waits_until_todays_pack_is_written(paths: HubPaths) -> None:
    cfg = cfgmod.StudyConfig()
    assert cli_rebuild._today_first(paths, cfg) == "today's pack is written first"
    _today_pack(paths, cfg)
    assert cli_rebuild._today_first(paths, cfg) == ""


def test_paused_study_does_not_hold_the_rebuild(paths: HubPaths) -> None:
    cfg = cfgmod.StudyConfig()
    state = runner.load_state(paths)
    state["paused"] = True
    runner.save_state(paths, state)
    assert cli_rebuild._today_first(paths, cfg) == ""
