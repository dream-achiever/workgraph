# SPDX-License-Identifier: Apache-2.0
"""run_job keeps a failed step's output tail (report, history); a passing
step keeps none, as before. The built-in health job is valid."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from health_hub import LEADS_TAIL
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import runner
from workgraph.agents.schedule.model import BUILTINS, Job, Step, builtin_job
from workgraph.agents.schedule.runner import Env, StepResult


def _env(exit_: int, tail: str) -> Env:
    env = Env()
    env.step = lambda argv, t, log, **kw: StepResult(argv, exit_, 1.0, tail)
    env.notify = lambda title, msg: True
    env.now = lambda: dt.datetime(2026, 12, 10, 12, 20)
    env.installing = lambda: False
    env.sleep = lambda s: None
    return env


def _job() -> Job:
    return Job(name="career-leads", steps=[Step(["workgraph", "x"])], at=["11:30"])


def test_failed_step_keeps_its_tail_in_history_and_report(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    r = runner.run_job(paths, _job(), env=_env(1, "boom\nValueError: bad"))
    assert r.steps[0]["tail"].endswith("ValueError: bad")
    row = json.loads(runner.history_file(paths).read_text().splitlines()[-1])
    assert row["steps"][0]["tail"].endswith("ValueError: bad")
    assert "ValueError: bad" in runner.report_file(paths, "career-leads").read_text()


def test_passing_step_keeps_no_tail(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    r = runner.run_job(paths, _job(), env=_env(0, "lots of output"))
    assert r.steps[0]["tail"] == ""
    assert "lots of output" not in runner.report_file(paths, "career-leads").read_text()


def test_reinstall_mid_run_tail_reaches_the_remedy(tmp_path: Path) -> None:
    r = runner.run_job(HubPaths(tmp_path), _job(), env=_env(1, LEADS_TAIL))
    assert r.remedy and r.remedy["name"] == "updated-mid-run"
    assert "task_scope" in r.steps[0]["tail"]


def test_builtin_health_job() -> None:
    assert "health" in BUILTINS
    job = builtin_job("health")
    job.validate()
    assert job.at == ["21:45"] and job.on == ["login"] and not job.models
    assert job.steps[0].argv[:4] == ["workgraph", "agents", "health", "run"]
