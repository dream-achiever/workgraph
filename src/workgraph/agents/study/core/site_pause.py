# SPDX-License-Identifier: Apache-2.0
"""Learning-site domains paused for a while (``~/.agents/study/sites-paused.json``).

A domain that has not resolved for days costs every study run a DNS wait and
a log line. The daily health check (``workgraph agents health``) pauses such
a domain for a few days instead of removing it: the site stays in
``sites.json`` and is read again once the pause ends or is undone. No file
means nothing is paused (the behaviour before pauses existed).
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, study_dir, write_json


def pause_file(paths: HubPaths) -> Path:
    return study_dir(paths) / "sites-paused.json"


def _hosts(paths: HubPaths) -> dict[str, dict[str, Any]]:
    raw = read_obj(pause_file(paths)).get("hosts") or {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)}


def paused(paths: HubPaths, today: dt.date | None = None) -> set[str]:
    """Hosts paused on ``today`` (a pause ends after its ``until`` day)."""
    today = today or clock.today()
    out = set()
    for host, row in _hosts(paths).items():
        try:
            if dt.date.fromisoformat(str(row.get("until"))) >= today:
                out.add(host)
        except ValueError:
            continue
    return out


def pause(
    paths: HubPaths, host: str, days: int, why: str, now: dt.datetime | None = None
) -> dt.date:
    """Pause ``host`` for ``days`` days; returns the last paused day."""
    now = now or clock.local()
    until = now.date() + dt.timedelta(days=max(1, days) - 1)
    data = read_obj(pause_file(paths))
    hosts: dict[str, Any] = dict(data.get("hosts") or {})
    hosts[host] = {
        "until": until.isoformat(),
        "why": why[:200],
        "at": now.isoformat(timespec="seconds"),
    }
    data["hosts"] = hosts
    write_json(pause_file(paths), data)
    return until


def unpause(paths: HubPaths, host: str) -> bool:
    data = read_obj(pause_file(paths))
    hosts: dict[str, Any] = dict(data.get("hosts") or {})
    if host not in hosts:
        return False
    del hosts[host]
    data["hosts"] = hosts
    write_json(pause_file(paths), data)
    return True
