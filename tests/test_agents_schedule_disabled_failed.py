# SPDX-License-Identifier: Apache-2.0
"""A job you turned off keeps its last run's result, but an old failure of a
disabled job is no failed job (``schedule.model.failing``).

Before: ``campaign-ai-dlc.codekb-preprod-sync`` was disabled after it failed
on 2026-12-19; `schedule status`, the hub review's failed-job count and the
inbox still counted it, and the inbox ranked it the #1 defect for 6 days."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.inbox import sources
from workgraph.agents.schedule import runner
from workgraph.agents.schedule.model import (
    Job,
    Step,
    failing,
    load_state,
    save_jobs,
    save_state,
)

FAILED = {"last_status": "failed", "last_start": "2026-12-19T11:11:27", "last_exit": 2}


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    p = HubPaths(tmp_path)
    off = Job("off", [Step(["echo", "hi"])], every_minutes=5)
    off.enabled = False
    on = Job("on", [Step(["echo", "hi"])], every_minutes=5)
    save_jobs(p, {"off": off, "on": on})
    state = load_state(p)
    state["jobs"] = {"off": dict(FAILED), "on": dict(FAILED)}
    save_state(p, state)
    return p


def test_failing_needs_an_enabled_job() -> None:
    job = Job("j", [Step(["a"])], every_minutes=5)
    assert failing(job, FAILED)
    assert not failing(job, {"last_status": "ok"})
    job.enabled = False
    assert not failing(job, FAILED)


def test_failed_count_and_review_lines_leave_out_a_disabled_job(
    paths: HubPaths,
) -> None:
    assert runner.failed_count(paths) == 1
    lines = runner.problem_lines(paths)
    assert any(line.startswith("job on failed at") for line in lines)
    assert not any("job off" in line for line in lines)


def test_inbox_ranks_no_defect_for_a_disabled_job(paths: HubPaths) -> None:
    items = sources.job_items(paths, time.time())
    assert [i.id for i in items] == ["on"]
