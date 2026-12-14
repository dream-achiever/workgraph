# SPDX-License-Identifier: Apache-2.0
"""Run a command with a time limit that stops the command *and* its children.

``subprocess.run(timeout=...)`` kills only the direct child. A command that
started its own children (the office queue runs ``study rebuild``, which runs
for hours) leaves them running with nobody reading their output: they go on
working unseen and later crash with "Broken pipe" halfway through a write.

Here the command gets its own process group. On the time limit the whole
group gets SIGTERM (so a well-behaved child can undo half-done work), then
SIGKILL after ``grace`` seconds. An interrupt of the caller (Ctrl-C) stops
the group too, since a separate group no longer receives the terminal's
signal by itself.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass

GRACE_S = 20.0
DUMP_WAIT_S = 2.0  # time for a stopped step to print its stack (``dump``)


@dataclass(frozen=True, slots=True)
class Done:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool


def _signal_group(pid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


def _drain(proc: subprocess.Popen[str], timeout: float) -> tuple[str, str]:
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:  # a child that left the group holds the pipe
        proc.kill()
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
        proc.wait()
        return "", ""
    return out or "", err or ""


def _dump(proc: subprocess.Popen[str], sig: int) -> None:
    """Ask the command itself (not its children) to print its stack, then
    give it ``DUMP_WAIT_S`` to do so (``support.dump_stack_on_signal``)."""
    import time

    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(proc.pid, sig)
        time.sleep(DUMP_WAIT_S)


def stop(
    proc: subprocess.Popen[str], grace: float = GRACE_S, dump: int | None = None
) -> tuple[str, str]:
    """SIGTERM the group, SIGKILL it after ``grace`` s; the output read so far.
    ``dump``: a signal sent to the command first so it prints where it was."""
    if dump is not None:
        _dump(proc, dump)
    _signal_group(proc.pid, signal.SIGTERM)
    try:
        out, err = proc.communicate(timeout=grace)
        return out or "", err or ""
    except subprocess.TimeoutExpired:
        _signal_group(proc.pid, signal.SIGKILL)
        return _drain(proc, grace)


def run(
    argv: list[str],
    timeout: float,
    *,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
    grace: float = GRACE_S,
    dump: int | None = None,
) -> Done:
    """Run ``argv``, capture its output; exit 124 and ``timed_out`` when the
    whole process group was stopped at ``timeout`` seconds (``dump``: see
    :func:`stop`)."""
    proc = subprocess.Popen(  # argv list, no shell
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=dict(env) if env is not None else None,
        cwd=cwd,
        start_new_session=True,  # its own group: a time limit reaches every child
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        out, err = stop(proc, grace, dump)
        return Done(124, out, err, True)
    except BaseException:  # Ctrl-C or a kill of the caller: do not orphan it
        stop(proc, grace)
        raise
    return Done(proc.returncode, out or "", err or "", False)
