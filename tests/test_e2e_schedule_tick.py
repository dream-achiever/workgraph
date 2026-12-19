# SPDX-License-Identifier: Apache-2.0
"""Smoke test (ADR-0104): one real dispatcher tick (``schedule dispatch``)
runs due jobs as subprocesses and holds each to its output contract: the
job that wrote its output is ``ok``, the one that did not is ``incomplete``
in the history, and ``health status`` shows it as an output issue."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import e2e_hub
from workgraph.agents.schedule import runner
from workgraph.agents.schedule.model import Job, Step, save_jobs

pytestmark = pytest.mark.e2e


def test_one_tick_verifies_each_jobs_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = e2e_hub.make_hub(tmp_path, monkeypatch)
    out = tmp_path / "out.md"
    save_jobs(
        paths,
        {
            "writer": Job(
                "writer",
                [Step(["/bin/sh", "-c", f"echo hello > '{out}'"], 30)],
                every_minutes=5,
                notify="never",
                writes=[{"path": "~/out.md", "fresh_within": "1h", "min_bytes": 1}],
            ),
            "lazy": Job(
                "lazy",
                [Step(["/usr/bin/true"], 30)],
                every_minutes=5,
                notify="never",
                writes=["~/never.md"],
            ),
        },
    )
    rc, text = e2e_hub.cli("agents", "schedule", "dispatch", "--json")
    assert rc == 0, text
    rows = {
        r["job"]: r
        for r in map(json.loads, runner.history_file(paths).read_text().splitlines())
    }
    assert rows["writer"]["status"] == "ok" and rows["writer"]["contract"] == []
    assert rows["lazy"]["status"] == "incomplete"
    assert rows["lazy"]["contract"][0]["cause"] == "output-missing"
    rc, text = e2e_hub.cli("agents", "schedule", "status")
    assert "writer: ok" in text and "contract ok (1 output(s))" in text
    assert "lazy: incomplete" in text
    assert "contract BROKEN: output-missing: ~/never.md" in text
    rc, text = e2e_hub.cli("agents", "health", "status", "lazy")
    assert "output-missing" in text and "~/never.md" in text
