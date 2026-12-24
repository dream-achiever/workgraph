# SPDX-License-Identifier: Apache-2.0
"""One state layer: safe JSON reads, atomic writes, locked appends, WAL SQLite,
timed subprocesses.

Every module that keeps state on disk goes through these helpers (ADR-0102), so
a crash, a ``kill -9`` or two processes at once never leave a half-written
file, interleaved log lines, a "database is locked" error or a hung command.
``tests/test_state_bans.py`` keeps the old patterns from coming back.

Standard library only, and nothing from ``workgraph.agents``, so the core can
use it too.
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import logging
import os
import shlex
import sqlite3
import stat
import subprocess
import time
import urllib.parse
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

from workgraph import wiring

log = logging.getLogger(__name__)

StrPath = str | os.PathLike[str]

_TEMP_TRIES = 100


# -- atomic writes -----------------------------------------------------------


def _open_temp(target: Path, perms: int) -> tuple[int, Path]:
    """A new, unique temp file beside ``target`` (same file system, so the
    final rename is atomic). Created with ``O_EXCL``: two writers never share
    one. ``perms`` goes through the umask, like a plain ``open``."""
    for _ in range(_TEMP_TRIES):
        tmp = target.with_name(
            f".{target.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
        )
        try:
            return os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, perms), tmp
        except FileExistsError:
            continue
    raise FileExistsError(f"no free temp name beside {target}")


def _fsync_dir(folder: Path) -> None:
    """Make the rename itself durable; a file system that cannot is fine."""
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_text_atomic(
    path: StrPath, text: str, *, mode: int | None = None, encoding: str = "utf-8"
) -> None:
    """Write ``text`` to ``path`` so readers see the old file or the new one,
    never a part. A unique temp file in the same folder is written, flushed
    and fsynced, then renamed over ``path``; the temp file is removed if
    anything fails. ``mode`` sets the permission bits; with ``None`` an
    existing file keeps its bits and a new one gets the umask default. A
    symlink at ``path`` is kept: its target is replaced."""
    write_bytes_atomic(path, text.encode(encoding), mode=mode)


def write_bytes_atomic(path: StrPath, data: bytes, *, mode: int | None = None) -> None:
    """``data`` written to ``path`` atomically (see ``write_text_atomic``)."""
    target = Path(path)
    if target.is_symlink():
        target = Path(os.path.realpath(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    keep = mode
    if keep is None:
        with contextlib.suppress(FileNotFoundError):
            keep = stat.S_IMODE(target.stat().st_mode)
    fd, tmp = _open_temp(target, 0o666 if keep is None else keep)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if keep is not None:
            os.chmod(tmp, keep)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _fsync_dir(target.parent)
    _sweep_orphans(target)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # someone else's live process
    return True


def _sweep_orphans(target: Path) -> None:
    """Remove temp files of ``target`` left by a writer killed mid-write
    (``kill -9`` cannot clean up); a live writer's temp file is kept."""
    prefix = f".{target.name}."
    with contextlib.suppress(OSError):
        for entry in os.scandir(target.parent):
            name = entry.name
            if not (name.startswith(prefix) and name.endswith(".tmp")):
                continue
            pid = name[len(prefix) :].split(".", 1)[0]
            if pid.isdigit() and int(pid) != os.getpid() and not _pid_alive(int(pid)):
                with contextlib.suppress(OSError):
                    os.unlink(entry.path)


def write_json_atomic(
    path: StrPath, data: Any, *, indent: int | None = 2, mode: int | None = None
) -> None:
    """``data`` as JSON plus a newline, written atomically. Byte-identical to
    the old ``study.config.write_json`` (``json.dumps(data, indent=2) + "\\n"``)."""
    write_text_atomic(path, json.dumps(data, indent=indent) + "\n", mode=mode)


# -- reads -------------------------------------------------------------------

CORRUPT_SUFFIX = ".corrupt-"


def read_json(
    path: StrPath,
    *,
    default: Any,
    version: int | None = None,
    migrate: Callable[[Any, int], Any] | None = None,
) -> Any:
    """The JSON value saved at ``path``, read the one safe way (ADR-0102).

    - Missing file: a copy of ``default``.
    - Broken file (not JSON, not UTF-8, empty): moved aside to
      ``<file>.corrupt-<time>`` so nothing is lost, reported through
      ``report.exception`` (``Handled.FALLBACK``), and a copy of ``default``
      comes back. The file is moved only if it is still the one that was read,
      so a good file another process wrote meanwhile is never moved.
    - ``version``: the version this code writes, kept in the file's top-level
      ``"version"`` key (none or not a number counts as 0). An older file goes
      through ``migrate(data, found_version)`` in memory; the caller's next
      write stores the new version (atomically, with the writers above). A
      newer file comes back as it is.

    Any other ``OSError`` (a folder, no permission) is raised, as
    ``read_text`` did. Valid input gives exactly what
    ``json.loads(path.read_text(encoding="utf-8"))`` gave."""
    target = Path(path)
    try:
        fd = os.open(target, os.O_RDONLY)
    except FileNotFoundError:
        return copy.deepcopy(default)
    try:
        held = os.fstat(fd)
        chunks = []
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
    finally:
        os.close(fd)
    try:
        data = json.loads(b"".join(chunks).decode("utf-8"))
    except ValueError as exc:  # JSONDecodeError, UnicodeDecodeError
        _set_aside(target, held, exc)
        return copy.deepcopy(default)
    if version is not None and isinstance(data, dict):
        found = data.get("version")
        found = found if isinstance(found, int) and not isinstance(found, bool) else 0
        if found < version and migrate is not None:
            data = migrate(data, found)
    return data


def _set_aside(target: Path, held: os.stat_result, exc: BaseException) -> None:
    """Rename a broken file to ``<name>.corrupt-<time>`` (its real file when
    ``target`` is a symlink) and report it; never raises."""
    real = Path(os.path.realpath(target))
    moved: Path | None = None
    try:
        now = real.stat()
        if (now.st_dev, now.st_ino) == (held.st_dev, held.st_ino):
            stamp = time.strftime("%Y%m%dT%H%M%S")
            moved = real.with_name(f"{real.name}{CORRUPT_SUFFIX}{stamp}")
            n = 1
            while moved.exists():
                n += 1
                moved = real.with_name(f"{real.name}{CORRUPT_SUFFIX}{stamp}-{n}")
            os.rename(real, moved)
    except OSError as err:  # gone or replaced meanwhile, read-only folder
        log.debug("read_json %s: not set aside (%s)", target, err)
        moved = None
    log.warning("read_json %s: broken JSON (%s); kept as %s", target, exc, moved)
    try:
        # report sits above state (report -> featurelog -> state): a
        # load_ref registry keeps the import graph acyclic (ADR-0105)
        swallow = wiring.load_ref("workgraph.report:exception")
        handled = wiring.load_ref("workgraph.report:Handled.FALLBACK")
        swallow(
            "state",
            f"read {target.name}: broken JSON, "
            + (f"kept as {moved.name}" if moved else "left in place"),
            exc,
            handled=handled,
            path=str(target),
        )
    except Exception:  # noqa: BLE001 - reporting must not break the read
        log.debug("read_json %s: not reported", target, exc_info=True)


# -- locks and appends -------------------------------------------------------


def _flock(fd: int, timeout: float | None, what: Path) -> None:
    if timeout is None:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"could not lock {what} within {timeout:g}s"
                ) from None
            time.sleep(0.02)


@contextlib.contextmanager
def locked(path: StrPath, *, timeout: float | None = None) -> Iterator[Path]:
    """Hold an exclusive lock on ``<path>.lock`` for the ``with`` block.

    Blocks until free, or raises ``TimeoutError`` after ``timeout`` seconds.
    Not re-entrant: do not nest two ``locked`` on the same path in one process.
    The lock file stays (removing it would let two holders race)."""
    target = Path(path)
    lock = target.with_name(target.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        _flock(fd, timeout, lock)
        try:
            yield lock
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def append_line(path: StrPath, line: str, *, mode: int | None = None) -> None:
    """Append ``line``, adding a newline when it has none (see ``append_text``)."""
    append_text(path, line if line.endswith("\n") else line + "\n", mode=mode)


def append_text(path: StrPath, text: str, *, mode: int | None = None) -> None:
    """Append ``text`` exactly, so writes from many processes never interleave
    or tear.

    The file's own descriptor is locked (no extra ``.lock`` file beside it),
    opened ``O_APPEND`` and written in one call; text holding several lines
    stays together. If the file was replaced (rotated) while this waited for
    the lock, it opens the new one. Empty text still creates the file, like
    ``open(path, "a")``. ``mode`` sets the bits of a file this creates (umask
    default otherwise)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    perms = 0o666 if mode is None else mode
    for _ in range(_TEMP_TRIES):
        fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, perms)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                if not _same_file(fd, target):
                    continue  # rotated while we waited: append to the new file
                if mode is not None and os.fstat(fd).st_size == 0:
                    os.fchmod(fd, mode)  # a file this call created
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view) :]
                return
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    raise OSError(f"{target} kept being replaced; line not appended")


def rewrite_text(path: StrPath, change: Callable[[str], str]) -> None:
    """Replace ``path`` with ``change(old text)`` while holding the lock that
    ``append_text`` takes, so a line appended at the same time is never lost
    (for trimming a log that is appended to). The new file is written
    atomically; an appender that waited follows it to the new file. A missing
    file is left missing."""
    target = Path(path)
    for _ in range(_TEMP_TRIES):
        try:
            fd = os.open(target, os.O_RDONLY)
        except FileNotFoundError:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                if not _same_file(fd, target):
                    continue  # replaced while we waited: rewrite the new one
                chunks = []
                while chunk := os.read(fd, 1 << 20):
                    chunks.append(chunk)
                write_text_atomic(target, change(b"".join(chunks).decode("utf-8")))
                return
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    raise OSError(f"{target} kept being replaced; not rewritten")


def _same_file(fd: int, path: Path) -> bool:
    try:
        now = path.stat()
    except FileNotFoundError:
        return False
    held = os.fstat(fd)
    return (held.st_dev, held.st_ino) == (now.st_dev, now.st_ino)


# -- SQLite ------------------------------------------------------------------


def connect(
    path: StrPath,
    *,
    readonly: bool = False,
    immutable: bool = False,
    wal: bool = True,
    timeout_s: float = 30.0,
    **kwargs: Any,
) -> sqlite3.Connection:
    """Open a SQLite database with a busy wait, so a second writer waits
    instead of failing with "database is locked".

    - Our own database (default): WAL journal, ``busy_timeout`` and
      ``synchronous=NORMAL``. An older non-WAL file switches on first open;
      if it is busy right then it stays as it is (no error).
    - ``wal=False``: keep the file's own journal mode. For another app's
      database we write on purpose, and for files built and then renamed over
      a live one (renaming a WAL database under its readers is unsafe).
    - ``readonly=True``: ``mode=ro``, nothing that writes.
    - ``immutable=True``: ``immutable=1`` for another app's live database
      (a browser's cookies or history): read-only and no locking at all.

    Extra keyword arguments go to ``sqlite3.connect``."""
    wait_ms = int(timeout_s * 1000)
    name = os.fspath(path)
    if readonly or immutable:
        flag = "immutable=1" if immutable else "mode=ro"
        uri = f"file:{urllib.parse.quote(name, safe='/')}?{flag}"
        con: sqlite3.Connection = sqlite3.connect(
            uri, uri=True, timeout=timeout_s, **kwargs
        )
        con.execute(f"PRAGMA busy_timeout={wait_ms}")  # this connection only
        return con
    if name != ":memory:":
        Path(name).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(name, timeout=timeout_s, **kwargs)
    con.execute(f"PRAGMA busy_timeout={wait_ms}")
    if wal:
        try:
            mode = con.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() == "wal":
                con.execute("PRAGMA synchronous=NORMAL")  # safe with WAL only
        except sqlite3.DatabaseError as exc:  # busy, read-only folder, not a db
            log.debug("sqlite %s: WAL not set (%s)", name, exc)
    return con


# -- subprocesses ------------------------------------------------------------


class CommandTimeout(subprocess.TimeoutExpired):
    """A command ran past its limit. Still a ``TimeoutExpired``, so existing
    handlers catch it; the message names the command."""

    def __str__(self) -> str:
        return (
            f"command timed out after {self.timeout:g}s and was stopped: "
            f"{_show(self.cmd)}"
        )


def _show(cmd: Any) -> str:
    if isinstance(cmd, (str, bytes)):
        return os.fsdecode(cmd)
    return shlex.join(os.fsdecode(part) for part in cmd)


def run(
    cmd: Sequence[StrPath] | str,
    *,
    timeout: float | None,
    reason: str = "",
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """``subprocess.run`` with a required ``timeout``. ``timeout=None`` (no
    limit) is allowed only with a ``reason`` (a server, an interactive
    command). Logs the command, exit code and duration; a timeout raises
    ``CommandTimeout`` naming the command."""
    if timeout is None and not reason.strip():
        raise ValueError(f"state.run({_show(cmd)}): timeout=None needs a reason=")
    start = time.monotonic()
    try:
        done = subprocess.run(cmd, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired as exc:
        log.warning("run %s: timed out after %ss", _show(cmd), timeout)
        raise CommandTimeout(exc.cmd, exc.timeout, exc.output, exc.stderr) from None
    log.debug(
        "run %s: exit %s in %.2fs",
        _show(cmd),
        done.returncode,
        time.monotonic() - start,
    )
    return done
