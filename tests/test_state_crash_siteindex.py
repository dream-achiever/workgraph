# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: site index reports survive a writer killed mid-write."""

from __future__ import annotations

import datetime as dt
from typing import Any

from state_crash import survives


def test_weekly_report_survives_a_kill(hub: Any, crash: None) -> None:
    from workgraph.agents.study import siteindex_weekly

    survives(siteindex_weekly.path(hub), lambda: siteindex_weekly.write(hub, "new"))


_HEALED: dict[str, Any] = {
    "failures": {},
    "killed_in": {},
    "last_ok": "",
    "actions": [],
    "needs_you": [],
    "crawl_minutes": 1,
    "runs": 1,
}


def test_heal_report_survives_a_kill(hub: Any, crash: None) -> None:
    from workgraph.agents.study import siteindex_heal

    now = dt.datetime(2026, 12, 19, 9, 0)
    survives(
        siteindex_heal.folder(hub) / "heal.md",
        lambda: siteindex_heal.report(hub, _HEALED, now),
    )
