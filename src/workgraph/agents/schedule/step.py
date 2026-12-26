# SPDX-License-Identifier: Apache-2.0
"""Run one step of a scheduled job: its command, environment and captured output
tail.

Split out of :mod:`workgraph.agents.schedule.runner` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import os
import re
import signal
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents import procgroup
from workgraph.agents.schedule import deadline as step_deadline
from workgraph.state import append_text
from workgraph.textnorm import normalise

TAIL_CHARS = 4000


# ---- environment (injectable) -----------------------------------------------------
@dataclass
class StepResult:
    argv: list[str]
    exit: int
    seconds: float
    tail: str = ""
    timed_out: bool = False


def _resolve(argv: list[str]) -> list[str]:
    out = [os.path.expanduser(a) if a.startswith("~") else a for a in argv]
    if out and out[0] == "workgraph":
        from workgraph.daemon import resolve_workgraph_executable

        return [*resolve_workgraph_executable(), *out[1:]]
    return out


def _env(home: Path) -> dict[str, str]:
    from workgraph.agents.hub.model_hours import BACKGROUND_ENV
    from workgraph.daemon import tool_path_dirs

    env = dict(os.environ)
    env["PATH"] = ":".join(tool_path_dirs(home))
    # model work in a job obeys the model hours; `schedule run NAME` (typed by
    # the developer) sets it to "0" first and is never held back
    env[BACKGROUND_ENV] = os.environ.get(BACKGROUND_ENV) or "1"
    # output reaches the log line by line: a step stopped at its time limit
    # still shows where it was (block-buffered output died with it, 2026-12-14)
    env["PYTHONUNBUFFERED"] = "1"
    return env


def run_step(argv: list[str], timeout_s: int, log: Path, cwd: str = "") -> StepResult:
    """Run one step, append its output to ``log``, keep the tail for matching."""
    start = time.monotonic()
    log.parent.mkdir(parents=True, exist_ok=True)
    real = _resolve(argv)
    try:
        # its own process group: the time limit stops the step and every
        # command it started (an office-queue rebuild), not only the step
        env = _env(Path.home())
        # the step can see when it will be stopped (schedule.deadline)
        env[step_deadline.DEADLINE_ENV] = step_deadline.stamp(timeout_s)
        # the step's feature log lines nest under its job (ADR-0098); the
        # log file is named after the job (log_file)
        from workgraph import featurelog

        env[featurelog.FEATURE_ENV] = env[featurelog.JOB_ENV] = log.stem
        env.pop(featurelog.RUN_ENV, None)
        # a workgraph step prints its stack before it is stopped (support.
        # dump_stack_on_signal); another program might take SIGUSR1 as "exit"
        dump = signal.SIGUSR1 if argv and argv[0] == "workgraph" else None
        done = procgroup.run(
            real,
            timeout_s,
            dump=dump,
            env=env,
            cwd=os.path.expanduser(cwd) if cwd else None,
        )
        rc, out, timed_out = done.returncode, done.stdout + done.stderr, done.timed_out
        if timed_out:
            out += f"\n[timed out after {timeout_s}s]"
            featurelog.write(  # the step's own spans never end: name it here
                {
                    "ev": "end",
                    "path": log.stem,
                    "job": log.stem,
                    "outcome": "timeout",
                    "kind": "timeout",
                    "msg": f"stopped at its time limit ({timeout_s}s): "
                    + " ".join(argv)[:120],
                    "fp": featurelog.fingerprint(log.stem, "timeout", ""),
                }
            )
    except OSError as exc:
        rc, out, timed_out = 127, f"cannot start {real[0]}: {exc}", False
    stamp = clock.local().isoformat(timespec="seconds")
    append_text(log, f"\n=== {stamp} $ {' '.join(argv)}\n{out}\n=== exit {rc}\n")
    return StepResult(
        argv, rc, round(time.monotonic() - start, 2), out[-TAIL_CHARS:], timed_out
    )


def memory_gated(requires: list[str]) -> bool:
    return any(r.partition(":")[0] == "memory" for r in requires)


@contextmanager
def _step_env(values: dict[str, str]) -> Generator[None]:
    """``values`` in this process's environment while the job's steps run
    (``run_step`` copies it); the jobs of one dispatcher run one at a time."""
    old = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# localmodels.memory.GATE_ENV (a test pins it): a job's steps load a local
# model only when it fits in free memory
MEMORY_GATE_ENV = "WORKGRAPH_MEMORY_GATE"

# a step that exits 75 (EX_TEMPFAIL) and prints ``deferred: REASON`` asks to
# run later (a model that does not fit in memory now): the job is deferred
DEFER_EXIT = 75
DEFER_LINE = re.compile(r"^deferred: (.+)$", re.M)


def step_deferred(res: StepResult) -> str:
    """The reason a step asked to run later, else ``""``."""
    if res.exit != DEFER_EXIT:
        return ""
    found = DEFER_LINE.findall(res.tail)
    return found[-1].strip() if found else ""


def failure_sig(steps: list[dict[str, Any]]) -> str:
    """What failed, without what changes between runs: the failed step, its
    exit code and the last line it printed."""
    bad = next((s for s in steps if s["exit"]), None)
    if bad is None:
        return ""
    lines = [ln for ln in str(bad.get("tail") or "").splitlines() if ln.strip()]
    last = normalise(lines[-1]) if lines else ""
    argv = " ".join(bad.get("argv") or [])
    return f"{argv}|{bad['exit']}|{last}"


def same_failure(was: Any, day: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    """``{"day", "sig", "count"}``: failures in a row on ``day`` that look
    the same (:func:`failure_sig`). ``model.parked`` reads it (ADR-0113)."""
    was = was if isinstance(was, dict) else {}
    sig = failure_sig(steps)
    again = was.get("day") == day and was.get("sig") == sig
    count = int(was.get("count", 0)) if again else 0
    return {"day": day, "sig": sig, "count": count + 1}
