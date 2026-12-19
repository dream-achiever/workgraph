# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: schedule state survives a writer killed mid-write, and trimming
the run history never drops a line another lane appends."""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from state_crash import seed, survives


def test_the_crash_fixture_tears_a_plain_write_text(
    tmp_path: Path, crash: None
) -> None:
    """The reference: an in-place write under ``crash`` loses the old file."""
    p = tmp_path / "f.md"
    with pytest.raises(AssertionError):
        survives(p, lambda: p.write_text("new", encoding="utf-8"))


def test_schedule_job_report_survives_a_kill(hub: Any, crash: None) -> None:
    from workgraph.agents.schedule import runner

    r = runner.RunReport(job="j", status="ok", started="2026-12-19T10:00:00")
    survives(runner.report_file(hub, "j"), lambda: runner._record(hub, r))


def _no_launchctl(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, 0, "", "")


def test_schedule_launchd_plist_survives_a_kill(hub: Any, crash: None) -> None:
    from workgraph.agents.schedule import launchd

    survives(
        launchd.plist_file(hub),
        lambda: launchd.install(hub, launchctl=_no_launchctl, load=False),
    )


def test_schedule_history_trim_keeps_lines_other_lanes_append(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another lane appends just before the trimmed history replaces the old
    one: its line must survive (it waits for the trim, then follows it)."""
    from workgraph import state
    from workgraph.agents.schedule import runner

    hist = runner.history_file(hub)
    seed(hist, "".join(f'{{"n": {i}}}\n' for i in range(10)))
    monkeypatch.setattr(runner, "HISTORY_KEEP_BYTES", 10)
    real_replace = os.replace
    lanes: list[threading.Thread] = []

    def other_lane_appends_then_replace(src: Any, dst: Any) -> None:
        if Path(dst) == hist and not lanes:
            lane = threading.Thread(
                target=state.append_line, args=(hist, '{"n": "other lane"}')
            )
            lanes.append(lane)
            lane.start()
            lane.join(0.3)  # old code: done; new code: waits for the trim's lock
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", other_lane_appends_then_replace)
    runner._record(hub, runner.RunReport(job="j", status="ok", started="t"))
    lanes[0].join(10)
    assert not lanes[0].is_alive()
    lines = hist.read_text().splitlines()
    assert '{"n": "other lane"}' in lines
    assert lines[0] == '{"n": 5}'
    assert any('"job": "j"' in line for line in lines)
