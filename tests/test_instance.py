# SPDX-License-Identifier: Apache-2.0
"""Single-instance lock tests."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from workgraph.config import AppConfig, DiscoveryConfig
from workgraph.discovery import ManualGitStateWatch
from workgraph.instance import (
    InstanceConflictError,
    InstanceLock,
    lock_path_for,
    pid_is_alive,
    read_lock_pid,
)
from workgraph.watch import prepare_watch_app


def test_acquire_and_release(tmp_path: Path) -> None:
    lock = InstanceLock(tmp_path)
    lock.acquire()
    assert lock.path.is_file()
    assert lock.path.read_text(encoding="utf-8").strip() == str(os.getpid())
    lock.release()
    assert not lock.path.exists()


def test_second_acquire_fails_while_held(tmp_path: Path) -> None:
    first = InstanceLock(tmp_path)
    first.acquire()
    second = InstanceLock(tmp_path)
    with pytest.raises(InstanceConflictError) as excinfo:
        second.acquire()
    assert excinfo.value.pid == os.getpid()
    assert "already running" in str(excinfo.value)
    first.release()


def test_stale_pidfile_is_taken_over(tmp_path: Path) -> None:
    """Leftover pidfile alone (no live flock holder) must not block start."""
    path = tmp_path / "watch.lock"
    path.write_text("999999999\n", encoding="utf-8")
    assert not pid_is_alive(999999999)
    lock = InstanceLock(tmp_path)
    lock.acquire()
    assert path.read_text(encoding="utf-8").strip() == str(os.getpid())
    lock.release()


def test_acquire_after_holder_killed_abruptly(tmp_path: Path) -> None:
    """kill -9 releases flock; next watch/acquire must start despite pidfile."""
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sys, time\n"
                "from pathlib import Path\n"
                "from workgraph.instance import InstanceLock\n"
                "lock = InstanceLock(Path(sys.argv[1]))\n"
                "lock.acquire()\n"
                "print('READY', flush=True)\n"
                "time.sleep(120)\n"
            ),
            str(tmp_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    try:
        line = holder.stdout.readline().strip()
        assert line == "READY", holder.stderr.read() if holder.stderr else ""
        dead_pid = holder.pid
        assert dead_pid is not None
        assert lock_path_for(tmp_path).is_file()
        assert read_lock_pid(lock_path_for(tmp_path)) == dead_pid

        # Abrupt death — not WatchApp.shutdown / SIGTERM cleanup.
        os.kill(dead_pid, signal.SIGKILL)
        holder.wait(timeout=5)
        assert not pid_is_alive(dead_pid)
        # Pidfile typically remains after kill -9 (no unlock/unlink).
        assert lock_path_for(tmp_path).is_file()
        assert read_lock_pid(lock_path_for(tmp_path)) == dead_pid

        # Real flock acquisition path (not pidfile-liveness alone).
        lock = InstanceLock(tmp_path)
        lock.acquire()
        assert read_lock_pid(lock_path_for(tmp_path)) == os.getpid()
        lock.release()

        # Product path: next prepare_watch_app must also succeed.
        app = prepare_watch_app(
            config=AppConfig(
                data_dir=tmp_path,
                discovery=DiscoveryConfig(roots=(), rescan_seconds=60),
            ),
            database_path=tmp_path / "db.sqlite3",
            git_watch=ManualGitStateWatch(),
            configure_logs=False,
        )
        assert read_lock_pid(lock_path_for(tmp_path)) == os.getpid()
        app.shutdown(wait_workers=False)
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)
        # Drain pipes to avoid ResourceWarning on some platforms.
        if holder.stdout:
            holder.stdout.close()
        if holder.stderr:
            holder.stderr.close()
