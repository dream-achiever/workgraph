# SPDX-License-Identifier: Apache-2.0
"""Single-instance lock for a workgraph data directory (macOS/Linux)."""

from __future__ import annotations

import contextlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from workgraph.log import get_logger

logger = get_logger(__name__)

LOCK_FILENAME = "watch.lock"


class InstanceConflictError(RuntimeError):
    """Raised when another live process already holds the data-dir lock."""

    def __init__(self, *, data_dir: Path, pid: int | None, lock_path: Path) -> None:
        self.data_dir = data_dir
        self.pid = pid
        self.lock_path = lock_path
        if pid is not None:
            msg = (
                f"another workgraph watch is already running for data_dir={data_dir} "
                f"(pid={pid}, lock={lock_path}). Stop it with "
                f"`workgraph daemon stop` or kill that process before starting again."
            )
        else:
            msg = (
                f"could not acquire instance lock for data_dir={data_dir} "
                f"(lock={lock_path}). Another process may hold it."
            )
        super().__init__(msg)


def lock_path_for(data_dir: Path) -> Path:
    """Return the pid/lock file path for ``data_dir``."""
    return data_dir.expanduser().resolve() / LOCK_FILENAME


def pid_is_alive(pid: int) -> bool:
    """True if ``pid`` exists (signal 0)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Exists but we can't signal it — treat as alive.
        return True
    return True


def read_lock_pid(path: Path) -> int | None:
    """Parse a pid from a lock file, or None if missing/invalid."""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text:
        return None
    try:
        return int(text.splitlines()[0].strip())
    except ValueError:
        return None


@dataclass
class InstanceLock:
    """Exclusive flock + pidfile under the data directory.

    Callers must :meth:`release` from the same process that :meth:`acquire`d.
    """

    data_dir: Path
    _fd: int | None = None
    _path: Path | None = None

    @property
    def path(self) -> Path:
        """Lock file path."""
        return self._path if self._path is not None else lock_path_for(self.data_dir)

    def acquire(self) -> None:
        """Take the exclusive flock or raise :class:`InstanceConflictError`.

        Authority is the OS flock, not pidfile existence. After kill -9 / crash,
        the kernel releases the flock automatically; a leftover pidfile is
        overwritten once this process successfully acquires the flock.
        """
        if sys.platform.startswith("win"):
            raise RuntimeError(
                "instance locking is not implemented on Windows in M4a "
                "(macOS-only milestone)"
            )
        import fcntl

        data = self.data_dir.expanduser().resolve()
        data.mkdir(parents=True, exist_ok=True)
        path = lock_path_for(data)
        self._path = path

        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            holder = read_lock_pid(path)
            if holder is not None and pid_is_alive(holder):
                raise InstanceConflictError(
                    data_dir=data, pid=holder, lock_path=path
                ) from exc
            # Flock still held (rare race / foreign holder) — refuse rather than
            # trusting a stale pidfile alone.
            raise InstanceConflictError(
                data_dir=data, pid=holder, lock_path=path
            ) from exc

        # Flock acquired: any prior pidfile content is stale — replace it.
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        os.fsync(fd)
        self._fd = fd
        logger.debug("acquired instance lock pid=%s path=%s", os.getpid(), path)

    def release(self) -> None:
        """Release flock and remove the lock file if we still own it."""
        if self._fd is None:
            return
        import fcntl

        path = self.path
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError:
            logger.exception("unlock failed for %s", path)
        with contextlib.suppress(OSError):
            os.close(self._fd)
        self._fd = None
        try:
            if path.is_file() and read_lock_pid(path) == os.getpid():
                path.unlink(missing_ok=True)
        except OSError:
            logger.exception("failed to remove lock file %s", path)
        logger.debug("released instance lock path=%s", path)

    def __enter__(self) -> InstanceLock:
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()
