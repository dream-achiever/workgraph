# SPDX-License-Identifier: Apache-2.0
"""procgroup.run: a time limit stops the command and every child it started
(the office queue's rebuild was left running unseen and died of a broken
pipe). Real short-lived /bin/sh processes; no models, no network."""

from __future__ import annotations

import os
import time
from pathlib import Path

from workgraph.agents import procgroup


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_output_and_exit_code_like_subprocess_run() -> None:
    done = procgroup.run(["/bin/sh", "-c", "echo out; echo err >&2; exit 3"], 10)
    assert (done.returncode, done.stdout, done.stderr, done.timed_out) == (
        3,
        "out\n",
        "err\n",
        False,
    )


def test_time_limit_stops_the_child_and_its_children(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    script = f"sleep 60 & echo $! > {pid_file}; echo started; wait"
    done = procgroup.run(["/bin/sh", "-c", script], 1, grace=2)
    assert done.timed_out and done.returncode == 124
    grandchild = int(pid_file.read_text())
    for _ in range(50):  # reaped by init shortly after the group kill
        if not _alive(grandchild):
            break
        time.sleep(0.05)
    assert not _alive(grandchild)


def test_sigterm_first_so_the_child_can_clean_up(tmp_path: Path) -> None:
    mark = tmp_path / "cleaned"
    script = f"trap 'echo bye > {mark}; exit 75' TERM; sleep 60 & wait; sleep 1"
    # the group signal ends ``sleep 60`` too: when ``wait`` returns for that
    # first, a script with nothing after it ends before its trap runs
    done = procgroup.run(["/bin/sh", "-c", script], 2, grace=5)
    assert done.timed_out and mark.read_text() == "bye\n"
