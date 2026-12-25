# SPDX-License-Identifier: Apache-2.0
"""``agents health status`` shows study failing while the newest daily pack
fails its gate (2026-12-25: the 12-22 pack failed "grounded", the issue went
QUIET after three ok study ticks on work-from-home days that wrote no pack,
and the row read ``study ok``)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.health import issues, providers, status
from workgraph.agents.hub import feature_hooks


def _pack(paths: HubPaths, name: str, pack: dict[str, Any]) -> None:
    d = paths.agents_dir / "study" / "packs" / name
    d.mkdir(parents=True)
    (d / "pack.json").write_text(json.dumps(pack), encoding="utf-8")


def test_newest_pack_failing_its_gate_is_an_open_study_defect(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _pack(paths, "2026-12-22-dive-deep", {"concept": "Dive deep", "questions": []})
    before = clock.local()
    [one] = providers.pack_gate(paths, dt.date(2026, 12, 1))
    assert (one.feature, one.name) == ("study", "pack-gate-failing")
    assert "2026-12-22-dive-deep" in one.text and "checked" in one.text
    assert one.last >= before  # seen now: earlier ok runs cannot close it
    assert issues.type_of(one.name, one.type) == "defect"
    # one issue for "the newest pack fails": its id does not move per day
    assert one.sig == "newest pack fails the gate"

    row = status.Row("study", found=[one])
    st = status.Status(clock.local(), 14, [row], {})
    assert status._row_state(st, row) == "FAIL"


def test_a_passing_newest_pack_is_no_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    _pack(paths, "2026-12-22-dive-deep", {"concept": "Dive deep"})
    gate = feature_hooks.load("study.gate")
    passing = [{"pack": "x", "ok": True, "results": []}]
    monkeypatch.setattr(gate, "report", lambda _d, days=7: (passing, 1))
    assert providers.pack_gate(paths, dt.date(2026, 12, 1)) == []


def test_no_packs_is_no_issue(tmp_path: Path) -> None:
    assert providers.pack_gate(HubPaths(tmp_path), dt.date(2026, 12, 1)) == []


def test_pack_gate_is_part_of_the_daily_deep_checks() -> None:
    assert providers.pack_gate in providers.DEEP
