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
    # hourly around the clock while online (2026-12-19), the slot unchanged
    assert job.every_minutes == 60 and job.requires == ["network"]
    assert job.steps[0].argv[:4] == ["workgraph", "agents", "health", "run"]


def test_package_metadata_lost_mid_reinstall_is_updated_mid_run() -> None:
    # 2026-12-19 00:51: `agents sync` (00:50:20-00:51:14) died with
    # "No package metadata was found." while the post-commit reinstall ran
    from workgraph.agents.schedule import remedies

    assert remedies.updated_mid_run("agents sync: No package metadata was found.")
    assert not remedies.updated_mid_run("agents sync: no such file")


def test_a_missing_job_script_has_its_own_remedy(tmp_path: Path) -> None:
    # 2026-12-18/19: codekb_preprod_sync.py lived on another branch
    from workgraph.agents import HubPaths
    from workgraph.agents.schedule import remedies

    r = remedies.match(
        HubPaths(tmp_path),
        "python3: can't open file '/x/y/codekb_preprod_sync.py': "
        "[Errno 2] No such file or directory",
    )
    assert r is not None and r.name == "missing-script"
    assert "--disabled" in r.remedy


def test_python_dash_m_during_a_reinstall_is_updated_mid_run() -> None:
    from workgraph.agents.schedule import remedies

    # 2026-12-22 14:45 study-repair: `python -m workgraph` while uv swapped it
    tail = (
        "/Users/x/.local/share/uv/tools/workgraph/bin/python: No module named workgraph"
    )
    assert remedies.updated_mid_run(tail)
    assert not remedies.updated_mid_run("/usr/bin/python3: No module named workgraph")
    assert not remedies.updated_mid_run("No module named workgraphs")
