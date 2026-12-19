# SPDX-License-Identifier: Apache-2.0
"""Smoke test (ADR-0104): the daily health check, through its CLI and as the
scheduled ``health`` job, leaves its whole output (contract + complete)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

import e2e_hub
from workgraph import clock
from workgraph.agents.health import complete as health_complete
from workgraph.agents.schedule.model import builtin_job, save_jobs

pytestmark = pytest.mark.e2e


def test_health_cli_and_job_leave_a_whole_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = e2e_hub.make_hub(tmp_path, monkeypatch)
    job = builtin_job("health")
    save_jobs(paths, {"health": job, "health-watch": builtin_job("health-watch")})
    rc, out = e2e_hub.cli("agents", "health", "status")
    assert rc == 0 and "health" in out
    now = clock.local()
    log: list[str] = []
    rep = e2e_hub.run_job(paths, job, now, log)
    assert rep.status == "ok", (rep.summary(), log)
    assert e2e_hub.broken(paths, job, now) == []
    v = health_complete.verdict(paths, now.astimezone())
    assert v.state == "complete", v.why
    rc, out = e2e_hub.cli("agents", "health", "status")
    assert "feature output today" in out and "health: complete" in out
    later = now + dt.timedelta(hours=30)
    assert any("output-stale" in b for b in e2e_hub.broken(paths, job, later))
