# SPDX-License-Identifier: Apache-2.0
"""``career calibration``: predicted readiness vs real round outcomes."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import calibration, debrief

NOW = dt.datetime(2026, 11, 24, 19, 0)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _rounds(paths: HubPaths, rows: Sequence[tuple[int | None, str]]) -> None:
    for i, (predicted, outcome) in enumerate(rows):
        debrief.record(
            paths,
            f"Co{i}",
            f"round {i}",
            [{"asked": f"question number {i}"}],
            now=NOW + dt.timedelta(minutes=i),
            outcome=outcome,
            predicted=predicted,
        )


def test_no_rounds(paths: HubPaths) -> None:
    rep = calibration.report(paths)
    assert rep["rounds"] == 0 and rep["brier"] is None
    assert rep["verdict"] == "not enough rounds (need 5)"
    assert "No rounds" in calibration.render(rep)


def test_per_level_share_brier_and_skips(paths: HubPaths) -> None:
    _rounds(
        paths,
        [
            (5, "pass"),
            (5, "fail"),
            (1, "fail"),
            (3, "pending"),  # skipped: no outcome yet
            (None, "pass"),  # skipped: no prediction
            (4, "withdrawn"),  # skipped
        ],
    )
    rep = calibration.report(paths)
    assert rep["rounds"] == 3
    five = rep["levels"][4]
    assert (five["rounds"], five["passed"], five["passed_share"]) == (2, 1, 0.5)
    assert rep["levels"][2]["rounds"] == 0 and rep["levels"][2]["passed_share"] is None
    # (0.9-1)^2 + (0.9-0)^2 + (0.1-0)^2 = 0.01 + 0.81 + 0.01 = 0.83 / 3
    assert rep["brier"] == pytest.approx(0.277, abs=0.001)
    assert rep["verdict"].startswith("not enough rounds")


@pytest.mark.parametrize(
    ("rows", "verdict"),
    [
        ([(5, "fail")] * 3 + [(4, "fail"), (4, "pass")], "overconfident"),
        ([(1, "pass")] * 3 + [(2, "offer"), (2, "fail")], "underconfident"),
        (
            [
                (5, "pass"),
                (5, "offer"),
                (1, "fail"),
                (1, "fail"),
                (4, "pass"),
                (2, "fail"),
            ],
            "calibrated",
        ),
    ],
)
def test_verdicts(paths: HubPaths, rows: list[tuple[int, str]], verdict: str) -> None:
    _rounds(paths, rows)
    assert calibration.report(paths)["verdict"] == verdict


def test_outcome_set_later_counts(paths: HubPaths) -> None:
    _rounds(paths, [(4, "pending")])
    assert calibration.report(paths)["rounds"] == 0
    rid = debrief.debriefs(paths)[0]["id"]
    debrief.set_outcome(paths, rid, "offer")
    assert calibration.report(paths)["levels"][3]["passed"] == 1


def test_cmd_and_parser(paths: HubPaths, capsys: Any) -> None:
    _rounds(paths, [(4, "pass")])
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    calibration.add_parser(sub)
    args = parser.parse_args(["calibration", "--json"])
    assert calibration.cmd(args, paths, None) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["rounds"] == 1 and data["levels"][3]["passed_share"] == 1.0
    args = parser.parse_args(["calibration"])
    assert calibration.cmd(args, paths, None) == 0
    out = capsys.readouterr().out
    assert "Verdict: not enough rounds (need 5)" in out and "Brier score" in out
