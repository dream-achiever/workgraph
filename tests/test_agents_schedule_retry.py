# SPDX-License-Identifier: Apache-2.0
"""agents schedule: a failed daily job retries the same day, a job waiting for
the internet runs as soon as it is back, short jobs run before long ones, and a
start during a reinstall of the tool's own environment is re-run."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import remedies, runner
from workgraph.agents.schedule.model import (
    FAILED_RETRIES_PER_DAY,
    Job,
    Step,
    due_reason,
    load_state,
    save_jobs,
)

T0 = dt.datetime(2026, 12, 10, 12, 20)  # a Thursday


def _failed(at: str, count: int) -> dict[str, object]:
    return {
        "last_status": "failed",
        "last_attempt": at,
        "failures": {"day": at[:10], "count": count},
    }


def test_failed_daily_job_retries_after_retry_minutes() -> None:
    job = Job("leads", [Step(["x"])], at=["11:30"], retry_minutes=15)
    st = _failed("2026-12-10T12:20:00", 1)
    assert due_reason(job, st, T0 + dt.timedelta(minutes=5), set()) == ""
    assert (
        due_reason(job, st, T0 + dt.timedelta(minutes=16), set())
        == "retry after failure"
    )


def test_failed_retries_stop_after_the_daily_limit() -> None:
    job = Job("leads", [Step(["x"])], at=["11:30"], retry_minutes=15)
    later = T0 + dt.timedelta(hours=1)
    st = _failed("2026-12-10T12:20:00", FAILED_RETRIES_PER_DAY + 1)
    assert due_reason(job, st, later, set()) == ""


def test_failure_from_yesterday_is_not_retried_today() -> None:
    job = Job("leads", [Step(["x"])], at=["11:30"], retry_minutes=15)
    st = _failed("2026-12-09T12:20:00", 1)
    # today's 11:30 slot is due as before, not a "retry after failure"
    assert due_reason(job, st, T0, set()) == "slot 11:30"


def test_interval_job_failure_keeps_its_interval() -> None:
    job = Job("q", [Step(["x"])], every_minutes=30)
    st = _failed("2026-12-10T12:20:00", 1)
    assert due_reason(job, st, T0 + dt.timedelta(minutes=16), set()) == ""
    assert due_reason(job, st, T0 + dt.timedelta(minutes=31), set()) == "every 30 min"


def test_failed_model_job_waits_for_the_model_hours() -> None:
    job = Job("leads", [Step(["x"])], at=["11:30"], models=True)
    st = _failed("2026-12-10T12:20:00", 1)
    late = T0 + dt.timedelta(hours=1)
    assert due_reason(job, st, late, set(), models_open=False) == ""


def test_network_deferral_retries_at_once_when_the_network_changes() -> None:
    job = Job("presence", [Step(["x"])], at=["08:30"], retry_minutes=15,
              requires=["network"])  # fmt: skip
    st = {
        "last_deferred": "2026-12-10T12:18:00",
        "last_skip_reason": "network: no default route",
    }
    assert due_reason(job, st, T0, set()) == ""  # 2 min later, no event: wait
    assert due_reason(job, st, T0, {"network-change"}) == "retry: network back"


def test_host_deferral_also_retries_on_network_change() -> None:
    job = Job("r", [Step(["x"])], at=["07:30"], requires=["host:example.org:443"])
    st = {
        "last_deferred": "2026-12-10T12:18:00",
        "last_skip_reason": "host:example.org:443: dns",
    }
    assert due_reason(job, st, T0, {"network-change"}) == "retry: network back"


def test_power_deferral_does_not_retry_on_network_change() -> None:
    job = Job("e", [Step(["x"])], at=["09:00"], requires=["ac-power"])
    st = {
        "last_deferred": "2026-12-10T12:18:00",
        "last_skip_reason": "ac-power: on battery",
    }
    assert due_reason(job, st, T0, {"network-change"}) == ""


def test_failures_are_counted_per_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    paths = HubPaths(tmp_path)
    job = Job("j", [Step(["x"])], at=["09:00"])
    report = runner.RunReport("j", "failed", T0.isoformat(), "slot")
    report.steps = [{"exit": 1}]
    runner._update_state(paths, job, report, T0)
    runner._update_state(paths, job, report, T0 + dt.timedelta(minutes=20))
    assert load_state(paths)["jobs"]["j"]["failures"] == {
        "day": "2026-12-10",
        "count": 2,
    }
    runner._update_state(paths, job, report, T0 + dt.timedelta(days=1))
    assert load_state(paths)["jobs"]["j"]["failures"] == {
        "day": "2026-12-11",
        "count": 1,
    }


def test_short_jobs_run_before_long_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    paths = HubPaths(tmp_path)
    save_jobs(
        paths,
        {
            "office-queue": Job("office-queue", [Step(["q"], 14400)], every_minutes=30),
            "study": Job("study", [Step(["s"], 2700)], every_minutes=30),
            "alpha": Job("alpha", [Step(["a"], 2700)], every_minutes=30),
        },
    )
    order: list[str] = []
    env = runner.Env()
    env.now = lambda: T0  # type: ignore[method-assign]
    env.boot_time = lambda: "boot"  # type: ignore[method-assign]
    env.net_fingerprint = lambda: "net"  # type: ignore[method-assign]
    env.notify = lambda *a: True  # type: ignore[method-assign]

    def step(argv: list[str], *_a: object, **_k: object) -> runner.StepResult:
        order.append(argv[0])
        return runner.StepResult(argv, 0, 0.0, "", False)

    env.step = step  # type: ignore[method-assign]
    runner.dispatch(paths, env=env)
    assert order == ["a", "s", "q"]  # same limit: by name; the long queue last


TRACE = """Traceback (most recent call last):
  File "/u/.local/share/uv/tools/workgraph/bin/workgraph", line 10, in <module>
  File "/u/.local/share/uv/tools/workgraph/lib/site-packages/mcp/server.py", line 86
ModuleNotFoundError: No module named 'mcp.server.experimental.task_scope'
"""


def test_reinstall_of_the_tool_environment_counts_as_mid_run() -> None:
    assert remedies.updated_mid_run(TRACE)
    # a missing module in some other program's traceback is not a reinstall
    other = TRACE.replace("uv/tools/workgraph", "venvs/other")
    assert not remedies.updated_mid_run(other)
    # the earlier shapes still match
    old = "ModuleNotFoundError: No module named 'workgraph.x'"
    assert remedies.updated_mid_run(old)


def test_a_start_while_the_tool_interpreter_is_missing_counts_as_mid_run() -> None:
    gone = (
        "cannot start /u/.local/share/uv/tools/workgraph/bin/python: [Errno 2] "
        "No such file or directory: '/u/.local/share/uv/tools/workgraph/bin/python'"
    )
    assert remedies.updated_mid_run(gone)
    # another program that cannot start is not a reinstall of workgraph
    assert not remedies.updated_mid_run(gone.replace("uv/tools/workgraph", "bin/x"))
