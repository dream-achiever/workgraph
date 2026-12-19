# SPDX-License-Identifier: Apache-2.0
"""Write the day's pack in a detached process that outlives its caller.

A pack takes 10-20 minutes of local-model work. Run inside a terminal, a chat
session or a scheduler step with a timeout, it died with its parent and lost
everything. The writer now runs in its own session (``setsid``), so closing
the terminal, ending an agent session or a step timeout cannot reach it; it
saves progress after every answer (``runner.save_partial``), so even a reboot
loses at most one answer. ``runner._generation_lock`` keeps it to one writer.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import clock, featurelog
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import study_dir
from workgraph.state import write_text_atomic

LOG_MAX_BYTES = 2_000_000


def _popen(*args: Any, **kwargs: Any) -> Any:
    """The one place a writer process starts (tests replace it)."""
    return subprocess.Popen(*args, **kwargs)


@dataclass(frozen=True)
class Started:
    pid: int
    log: Path


def log_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "logs" / "generate.log"


def worker_argv(
    force: bool, concept: str | None, on_battery: bool = False, prepare: bool = False
) -> list[str]:
    argv = [sys.executable, "-m", "workgraph", "agents", "study", "generate"]
    argv += ["--wait", "--show"]
    if prepare:
        argv.append("--prepare")
    if on_battery:
        argv.append("--on-battery")
    if force:
        argv.append("--force")
    if concept:
        argv += ["--concept", concept]
    return argv


@featurelog.feature("writer-start")
def start(
    paths: HubPaths,
    force: bool = False,
    concept: str | None = None,
    popen: Callable[..., Any] | None = None,
    on_battery: bool = False,
    prepare: bool = False,
) -> Started:
    """Start the pack writer detached; its output goes to ``generate.log``."""
    log = log_path(paths)
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.is_file() and log.stat().st_size > LOG_MAX_BYTES:
        log.replace(log.with_suffix(".log.1"))  # keep one older log
    with log.open("ab") as out:
        out.write(f"\n=== {clock.local().isoformat(timespec='seconds')}\n".encode())
        out.flush()
        proc = (popen or _popen)(
            worker_argv(force, concept, on_battery, prepare),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # no SIGHUP / process-group kill from the caller
            cwd=str(Path.home()),
            # the writer must use the hub that started it, never a default one
            env={
                **os.environ,
                "PYTHONUNBUFFERED": "1",
                "WORKGRAPH_HUB_HOME": str(paths.home),
            },
        )
    # heal.stuck stops only a writer started here, never a manual run
    with contextlib.suppress(OSError):
        write_text_atomic(pid_file(paths), f"{proc.pid}\n")
    return Started(proc.pid, log)


def pid_file(paths: HubPaths) -> Path:
    return log_path(paths).with_name("writer.pid")
