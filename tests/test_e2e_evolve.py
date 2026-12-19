# SPDX-License-Identifier: Apache-2.0
"""Smoke test (ADR-0104): the daily evolve run, through its CLI and as the
scheduled ``evolve`` job, writes its report and run record (contract)."""

from __future__ import annotations

from pathlib import Path

import pytest

import e2e_hub
from workgraph import clock
from workgraph.agents.evolve import config as ecfg
from workgraph.agents.evolve.cli import evolve_job

pytestmark = pytest.mark.e2e


def test_evolve_cli_and_job_write_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = e2e_hub.make_hub(tmp_path, monkeypatch)
    rc, out = e2e_hub.cli("agents", "evolve", "status")
    assert rc == 0, out
    job = evolve_job(ecfg.load(paths))
    now = clock.local()
    log: list[str] = []
    rep = e2e_hub.run_job(paths, job, now, log)
    assert rep.status == "ok", (rep.summary(), rep.contract, log)
    assert e2e_hub.broken(paths, job, now) == []
