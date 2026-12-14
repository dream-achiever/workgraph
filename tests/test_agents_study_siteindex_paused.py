# SPDX-License-Identifier: Apache-2.0
"""The site index honours sites-paused.json like the daily pack's site sync:
a host paused today (HTTP 429, or down for days per the daily health check)
is not crawled by the scheduled job; a manual run still reads it."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import site_pause, siteindex_run


def _site(host: str) -> dict[str, Any]:
    return {"host": host, "url": f"https://{host}/", "whole": False, "bookmarks": 1}


def _run(paths: HubPaths, today: dt.date, skip_done: bool, mp: Any) -> list[str]:
    sites = [_site("paused.example.org"), _site("open.example.org")]
    mp.setattr(siteindex_run.crawl, "candidates", lambda p, **k: sites)
    crawled: list[str] = []
    mp.setattr(
        siteindex_run.crawl, "crawl", lambda p, s, **k: crawled.append(s["host"]) or {}
    )
    siteindex_run.run(
        paths, today=today, skip_done=skip_done, get=lambda u: b"", signin_first=False
    )
    return crawled


def test_scheduled_run_skips_a_paused_site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    today = dt.date(2026, 12, 14)
    now = dt.datetime(2026, 12, 14, 9, 0)
    site_pause.pause(paths, "paused.example.org", 1, "HTTP 429", now)
    assert _run(paths, today, True, monkeypatch) == ["open.example.org"]


def test_manual_run_and_an_ended_pause_read_the_site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    today = dt.date(2026, 12, 14)
    site_pause.pause(
        paths, "paused.example.org", 1, "HTTP 429", dt.datetime(2026, 12, 14)
    )
    both = ["paused.example.org", "open.example.org"]
    assert _run(paths, today, False, monkeypatch) == both  # manual: as before
    later = today + dt.timedelta(days=5)  # the pause has ended
    assert _run(paths, later, True, monkeypatch) == both
