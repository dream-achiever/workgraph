# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: reports that jobs write (health, brief) survive a job killed
mid-write by its timeout."""

from __future__ import annotations

import datetime as dt
from typing import Any

from state_crash import survives


def test_health_report_survives_a_kill(hub: Any, crash: None) -> None:
    from workgraph.agents.health import report

    survives(report.health_file(hub), lambda: report.write(hub, "new"))


def test_brief_survives_a_kill(hub: Any, crash: None) -> None:
    from workgraph.agents.brief import runner

    now = dt.datetime(2026, 12, 19, 9, 0)
    survives(runner.output_path(hub), lambda: runner._write(hub, "new", [], now))
