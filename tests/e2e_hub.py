# SPDX-License-Identifier: Apache-2.0
"""Shared pieces of the per-feature smoke tests (``tests/test_e2e_*.py``,
ADR-0104): a temporary HOME, the real CLI run in-process, and a schedule
runner env whose ``workgraph`` steps run that same CLI in-process (no
network: tests/conftest.py; no real model: the fake runtime there)."""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import hours
from workgraph.agents.schedule import conditions, contract, contracts, runner
from workgraph.agents.schedule.model import Job

ONLINE = "default 192.168.1.1 UGScg en0\n"


def make_hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir(exist_ok=True)
    # the CLI resolves the hub through HubPaths.default (conftest sandboxes it)
    monkeypatch.setattr(HubPaths, "default", classmethod(lambda cls: cls(tmp_path)))
    paths = HubPaths(tmp_path)
    hours.save(paths, hours.Hours(start="09:00", end="17:30"))
    return paths


def cli(*argv: str) -> tuple[int, str]:
    """``workgraph ARGV`` in this process: (exit code, stdout + stderr)."""
    from workgraph.__main__ import main

    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            rc = main(list(argv))
        except SystemExit as exc:  # argparse errors
            rc = int(exc.code or 0)
    return rc, out.getvalue()


def in_process_env(
    now: Callable[[], dt.datetime], log: list[str] | None = None
) -> runner.Env:
    """A runner env: a ``workgraph`` step runs the CLI here, any other step
    runs as a real subprocess (no network either way)."""

    def step(
        argv: list[str], timeout: int, logf: Path, **kw: object
    ) -> runner.StepResult:
        if argv[0] == "workgraph":
            rc, text = cli(*argv[1:])
        else:
            done = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=dict(os.environ),
            )
            rc, text = done.returncode, done.stdout + done.stderr
        if log is not None:
            log.append(text)
        logf.parent.mkdir(parents=True, exist_ok=True)
        with logf.open("a", encoding="utf-8") as fh:
            fh.write(text)
        return runner.StepResult(argv, rc, 0.1, text[-2000:] if rc else "")

    return runner.Env(
        probes=conditions.Probes(
            routes=lambda: ONLINE,
            tcp=lambda h, p: "",
            command=lambda a: 0,
            power=lambda: (True, False),
            idle=lambda: 3600.0,
        ),
        step=step,
        now=now,
        sleep=lambda s: None,
        notify=lambda t, m: True,
        advise=lambda p, j, t: "",
        repair=lambda argv: 0,
        boot_time=lambda: "boot-1",
        net_fingerprint=lambda: "net-1",
        installing=lambda: False,
    )


def run_job(
    paths: HubPaths, job: Job, now: dt.datetime, log: list[str] | None = None
) -> runner.RunReport:
    """``job`` once through the schedule runner, as the dispatcher runs it."""
    return runner.run_job(
        paths, job, env=in_process_env(lambda: now, log), force=True, reason="e2e"
    )


def broken(paths: HubPaths, job: Job, now: dt.datetime) -> list[str]:
    """The job's output contract checked at ``now``: one line per break."""
    outs = contracts.outputs(job)
    assert outs, f"{job.name} has no output contract"
    return [b.line() for b in contract.verify(outs, now, home=paths.home)]
