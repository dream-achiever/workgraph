# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: the shared state layer (atomic writes, locked appends, SQLite
with a busy wait, timed subprocesses)."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import stat
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from workgraph import state

SRC = Path(__file__).resolve().parents[1] / "src"


def _old_write_json(path: Path, data: Any) -> None:
    """``study.config.write_json`` as it was before ADR-0102 (the reference)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _leftovers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".tmp"))


def _spawn(code: str, *args: str) -> subprocess.Popen[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(code), *args],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_all(procs: list[subprocess.Popen[str]]) -> None:
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err


# -- write_text_atomic / write_json_atomic -----------------------------------


@pytest.mark.parametrize(
    "data",
    [
        {"b": 1, "a": [1, 2, {"x": None}], "u": "ünïcode ✓", "f": 1.5},
        [],
        {},
        "text",
        {"nested": {"deep": {"list": list(range(5))}}},
    ],
)
def test_write_json_atomic_is_byte_identical_to_old_write_json(
    tmp_path: Path, data: Any
) -> None:
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    _old_write_json(old, data)
    state.write_json_atomic(new, data)
    assert new.read_bytes() == old.read_bytes()


def test_write_json_atomic_honours_indent_and_mode(tmp_path: Path) -> None:
    p = tmp_path / "deep" / "x.json"
    state.write_json_atomic(p, {"a": 1}, indent=None, mode=0o600)
    assert p.read_text() == '{"a": 1}\n'
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_write_text_atomic_creates_parents_and_replaces(tmp_path: Path) -> None:
    p = tmp_path / "a" / "b" / "f.txt"
    state.write_text_atomic(p, "one")
    state.write_text_atomic(p, "two")
    assert p.read_text() == "two"
    assert _leftovers(p.parent) == []


def test_new_file_gets_the_umask_default(tmp_path: Path) -> None:
    ref = tmp_path / "ref.txt"
    ref.write_text("x")  # what a plain write_text gives today
    p = tmp_path / "new.txt"
    state.write_text_atomic(p, "x")
    assert stat.S_IMODE(p.stat().st_mode) == stat.S_IMODE(ref.stat().st_mode)


def test_existing_file_keeps_its_mode(tmp_path: Path) -> None:
    p = tmp_path / "secret.json"
    p.write_text("{}")
    os.chmod(p, 0o640)
    state.write_text_atomic(p, "{1}")
    assert stat.S_IMODE(p.stat().st_mode) == 0o640


def test_explicit_mode_wins(tmp_path: Path) -> None:
    p = tmp_path / "f"
    p.write_text("x")
    state.write_text_atomic(p, "y", mode=0o600)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_symlink_is_kept_and_its_target_replaced(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text("old")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    state.write_text_atomic(link, "new")
    assert link.is_symlink()
    assert real.read_text() == "new"


def test_crash_after_temp_written_keeps_old_file_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "state.json"
    state.write_json_atomic(p, {"v": "old"})
    seen: list[str] = []

    def boom(src: Any, dst: Any) -> None:
        seen.append(Path(src).read_text())  # the temp file was fully written
        raise KeyboardInterrupt("killed mid-write")

    monkeypatch.setattr(state.os, "replace", boom)
    with pytest.raises(KeyboardInterrupt):
        state.write_json_atomic(p, {"v": "new"})
    assert seen == ['{\n  "v": "new"\n}\n']
    assert json.loads(p.read_text()) == {"v": "old"}
    assert _leftovers(tmp_path) == []


def test_crash_during_write_removes_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "s.json"
    p.write_text("old")

    def no_space(fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(state.os, "fsync", no_space)
    with pytest.raises(OSError, match="No space"):
        state.write_text_atomic(p, "new")
    assert p.read_text() == "old"
    assert _leftovers(tmp_path) == []


def test_temp_names_retry_on_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = iter([b"\x00" * 4, b"\x00" * 4, b"\x01" * 4])
    monkeypatch.setattr(state.os, "urandom", lambda n: next(names))
    state.write_text_atomic(tmp_path / "a", "1")  # takes 00000000, renamed away
    (tmp_path / f".a.{os.getpid()}.00000000.tmp").write_text("someone else's")
    state.write_text_atomic(tmp_path / "a", "2")  # 00000000 taken -> 01010101
    assert (tmp_path / "a").read_text() == "2"


def test_temp_names_exhausted_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state.os, "urandom", lambda n: b"\x00" * n)
    (tmp_path / f".a.{os.getpid()}.00000000.tmp").write_text("taken")
    with pytest.raises(FileExistsError, match="no free temp name"):
        state.write_text_atomic(tmp_path / "a", "x")


def test_directory_fsync_failure_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_open = os.open

    def no_dir_open(path: Any, flags: int, *a: Any) -> int:
        if flags == os.O_RDONLY and Path(path).is_dir():
            raise PermissionError("no dir fsync here")
        return real_open(path, flags, *a)

    monkeypatch.setattr(state.os, "open", no_dir_open)
    state.write_text_atomic(tmp_path / "x", "ok")
    assert (tmp_path / "x").read_text() == "ok"


_WRITER = """
import sys
from workgraph import state
path, who = sys.argv[1], sys.argv[2]
for i in range(200):
    state.write_json_atomic(path, {"who": who, "i": i, "pad": "x" * 2000})
"""


def test_two_processes_writing_200_times_always_leave_valid_json(
    tmp_path: Path,
) -> None:
    p = tmp_path / "shared.json"
    state.write_json_atomic(p, {"who": "start", "i": -1})
    procs = [_spawn(_WRITER, str(p), w) for w in ("a", "b")]
    reads = 0
    while any(proc.poll() is None for proc in procs):
        data = json.loads(p.read_text())  # never a torn file
        assert data["who"] in {"start", "a", "b"}
        reads += 1
    _wait_all(procs)
    final = json.loads(p.read_text())
    assert final["i"] == 199
    assert reads > 0
    assert _leftovers(tmp_path) == []


# -- locked / append_line ----------------------------------------------------


_APPENDER = """
import sys
from workgraph import state
path, who = sys.argv[1], sys.argv[2]
for i in range(1000):
    state.append_line(path, f"{who}:{i:04d}:" + who * 300)
"""


def test_two_processes_appending_1000_lines_each_never_interleave(
    tmp_path: Path,
) -> None:
    p = tmp_path / "log.jsonl"
    _wait_all([_spawn(_APPENDER, str(p), w) for w in ("a", "b")])
    lines = p.read_text().split("\n")
    assert lines[-1] == ""
    lines = lines[:-1]
    assert len(lines) == 2000
    for line in lines:
        who, _, rest = line.split(":")
        assert rest == who * 300, line[:60]
    for who in "ab":
        got = [int(x.split(":")[1]) for x in lines if x.startswith(who)]
        assert got == list(range(1000))
    assert not (tmp_path / "log.jsonl.lock").exists()  # no sibling lock file


def test_append_line_adds_one_newline_and_keeps_blocks_together(
    tmp_path: Path,
) -> None:
    p = tmp_path / "sub" / "f.log"
    state.append_line(p, "one")
    state.append_line(p, "two\n")
    state.append_line(p, "three\nfour\n")
    assert p.read_text() == "one\ntwo\nthree\nfour\n"


def test_append_text_writes_exact_bytes_and_creates_on_empty(tmp_path: Path) -> None:
    p = tmp_path / "exact.log"
    state.append_text(p, "")
    assert p.exists() and p.read_text() == ""  # like open(p, "a")
    state.append_text(p, "\n=== head\nno newline at end")
    state.append_text(p, "\n=== next\n")
    assert p.read_text() == "\n=== head\nno newline at end\n=== next\n"


def test_append_line_mode_applies_to_a_new_file_only(tmp_path: Path) -> None:
    p = tmp_path / "private.jsonl"
    state.append_line(p, "{}", mode=0o600)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    os.chmod(p, 0o640)
    state.append_line(p, "{}", mode=0o600)
    assert stat.S_IMODE(p.stat().st_mode) == 0o640


def test_append_line_follows_a_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "r.log"
    p.write_text("old\n")
    real_flock = state.fcntl.flock
    rotated: list[bool] = []

    def flock_then_rotate(fd: int, op: int) -> None:
        real_flock(fd, op)
        if not rotated and op == state.fcntl.LOCK_EX:
            rotated.append(True)  # another process rotates while we wait
            p.replace(tmp_path / "r.log.1")

    monkeypatch.setattr(state.fcntl, "flock", flock_then_rotate)
    state.append_line(p, "new")
    assert p.read_text() == "new\n"
    assert (tmp_path / "r.log.1").read_text() == "old\n"


def test_append_line_gives_up_when_the_file_keeps_vanishing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "gone.log"
    monkeypatch.setattr(state, "_same_file", lambda fd, path: False)
    with pytest.raises(OSError, match="kept being replaced"):
        state.append_line(p, "x")


def test_same_file_false_when_deleted(tmp_path: Path) -> None:
    p = tmp_path / "x"
    fd = os.open(p, os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        p.unlink()
        assert state._same_file(fd, p) is False
    finally:
        os.close(fd)


def test_append_line_writes_everything_after_a_short_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = os.write

    def short(fd: int, data: Any) -> int:
        return real_write(fd, bytes(data[:3]))

    monkeypatch.setattr(state.os, "write", short)
    p = tmp_path / "s.log"
    state.append_line(p, "abcdefgh")
    assert p.read_text() == "abcdefgh\n"


def test_locked_excludes_a_second_holder_and_times_out(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    with state.locked(p) as lock:
        assert lock == tmp_path / "state.json.lock"
        holder = _spawn(
            """
            import sys
            from workgraph import state
            try:
                with state.locked(sys.argv[1], timeout=0.2):
                    print("got it")
            except TimeoutError as exc:
                print("timeout:", exc)
            """,
            str(p),
        )
        out, _ = holder.communicate(timeout=60)
    assert out.startswith("timeout: could not lock")
    with state.locked(p, timeout=1):
        pass  # free again


def test_locked_timeout_in_process(tmp_path: Path) -> None:
    p = tmp_path / "f"
    with (
        state.locked(p),
        pytest.raises(TimeoutError, match=r"could not lock .*f\.lock within 0\.1s"),
        state.locked(p, timeout=0.1),
    ):
        pass  # pragma: no cover - never reached


def test_locked_waits_for_the_holder_without_timeout(tmp_path: Path) -> None:
    p = tmp_path / "f"
    order: list[str] = []

    def second() -> None:
        with state.locked(p):
            order.append("second")

    with state.locked(p):
        t = threading.Thread(target=second)
        t.start()
        time.sleep(0.2)
        order.append("first")
    t.join(10)
    assert order == ["first", "second"]


# -- connect -----------------------------------------------------------------


def _pragma(con: sqlite3.Connection, name: str) -> Any:
    return con.execute(f"PRAGMA {name}").fetchone()[0]


def test_connect_sets_wal_busy_timeout_and_synchronous(tmp_path: Path) -> None:
    con = state.connect(tmp_path / "d" / "ours.db", timeout_s=7)
    try:
        assert _pragma(con, "journal_mode") == "wal"
        assert _pragma(con, "busy_timeout") == 7000
        assert _pragma(con, "synchronous") == 1  # NORMAL
    finally:
        con.close()


def test_connect_switches_an_old_rollback_database_without_migration(
    tmp_path: Path,
) -> None:
    p = tmp_path / "old.db"
    old = sqlite3.connect(p)
    old.execute("create table t(x)")
    old.execute("insert into t values (1)")
    old.commit()
    old.close()
    con = state.connect(p)
    try:
        assert _pragma(con, "journal_mode") == "wal"
        assert con.execute("select x from t").fetchall() == [(1,)]
    finally:
        con.close()
    ro = state.connect(p, readonly=True)  # an existing WAL db opens read-only
    try:
        assert ro.execute("select count(*) from t").fetchone() == (1,)
    finally:
        ro.close()


def test_connect_wal_false_keeps_the_journal_mode(tmp_path: Path) -> None:
    con = state.connect(tmp_path / "app.db", wal=False, timeout_s=3)
    try:
        assert _pragma(con, "journal_mode") == "delete"
        assert _pragma(con, "busy_timeout") == 3000
    finally:
        con.close()


def test_connect_memory_and_extra_kwargs(tmp_path: Path) -> None:
    con = state.connect(":memory:", isolation_level=None)
    try:
        assert con.isolation_level is None
        assert _pragma(con, "synchronous") == 2  # memory is not WAL: FULL kept
        con.execute("create table t(x)")
    finally:
        con.close()
    assert list(tmp_path.iterdir()) == []


def test_connect_busy_wal_switch_is_not_an_error(tmp_path: Path) -> None:
    p = tmp_path / "busy.db"
    holder = sqlite3.connect(p)
    holder.execute("create table t(x)")
    holder.commit()
    holder.execute("begin exclusive")
    try:
        con = state.connect(p, timeout_s=0.1)  # cannot switch now: no error
        try:
            assert _pragma(con, "busy_timeout") == 100
            holder.rollback()
            assert _pragma(con, "journal_mode") == "delete"  # left as it was
        finally:
            con.close()
    finally:
        holder.close()


@pytest.mark.parametrize("flags", [{"readonly": True}, {"immutable": True}])
def test_connect_readonly_cannot_write_and_sets_no_wal(
    tmp_path: Path, flags: dict[str, bool]
) -> None:
    p = tmp_path / "foreign db #1.sqlite"  # space and '#' must be quoted
    src = sqlite3.connect(p)
    src.execute("create table t(x)")
    src.commit()
    src.close()
    con = state.connect(p, **flags)
    try:
        assert con.execute("select count(*) from t").fetchone() == (0,)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            con.execute("insert into t values (1)")
    finally:
        con.close()
    with open(p, "rb") as fh:
        assert fh.read(20)[18] == 1  # header still says rollback journal
    assert sorted(x.name for x in tmp_path.iterdir()) == [p.name]


def test_a_second_writer_waits_instead_of_database_is_locked(tmp_path: Path) -> None:
    p = tmp_path / "w.db"
    # check_same_thread=False: the first connection commits from a thread
    first = state.connect(p, check_same_thread=False)
    first.execute("create table t(x)")
    first.commit()
    released = threading.Event()

    def release_later() -> None:
        time.sleep(0.5)
        first.commit()
        released.set()

    first.execute("begin immediate")
    first.execute("insert into t values (1)")
    t = threading.Thread(target=release_later)
    t.start()
    second = state.connect(p, timeout_s=10)
    try:
        start = time.monotonic()
        second.execute("insert into t values (2)")  # waits for the lock
        second.commit()
        assert time.monotonic() - start >= 0.3
        assert released.is_set()
    finally:
        t.join(10)
        second.close()
        first.close()


# -- run ---------------------------------------------------------------------


def test_run_returns_the_completed_process_and_logs_exit_and_duration(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="workgraph.state"):
        done = state.run(["sh", "-c", "exit 3"], timeout=30, capture_output=True)
    assert done.returncode == 3
    msg = caplog.records[-1].getMessage()
    assert msg.startswith("run sh -c 'exit 3': exit 3 in ")
    assert msg.endswith("s")


def test_run_timeout_raises_a_clear_error_naming_the_command(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with (
        caplog.at_level(logging.WARNING, logger="workgraph.state"),
        pytest.raises(state.CommandTimeout) as info,
    ):
        state.run(["sleep", "999"], timeout=0.3)
    err = info.value
    assert isinstance(err, subprocess.TimeoutExpired)  # old handlers still work
    assert str(err) == "command timed out after 0.3s and was stopped: sleep 999"
    assert "timed out" in caplog.records[-1].getMessage()


def test_run_refuses_a_missing_timeout() -> None:
    with pytest.raises(TypeError, match="timeout"):
        state.run(["true"])  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="timeout=None needs a reason"):
        state.run(["true"], timeout=None)
    with pytest.raises(ValueError, match="needs a reason"):
        state.run("true", timeout=None, reason="  ")


def test_run_no_limit_with_a_reason(tmp_path: Path) -> None:
    done = state.run(
        "echo hi", timeout=None, reason="test: shell string", shell=True,
        capture_output=True, text=True,
    )  # fmt: skip
    assert done.stdout == "hi\n"


def test_command_timeout_shows_string_and_bytes_commands() -> None:
    assert "sleep 5" in str(state.CommandTimeout("sleep 5", 1))
    assert "x y" in str(state.CommandTimeout(b"x y", 1))
    assert "'a b' c" in str(state.CommandTimeout([Path("a b"), "c"], 1))


def test_a_writer_killed_mid_write_leaves_no_temp_file_after_the_next_write(
    tmp_path: Path,
) -> None:
    """``kill -9`` mid-write leaves ``.name.<pid>.<rand>.tmp``; the next write
    of the same file removes it, but never a live writer's (or another file's)."""
    target = tmp_path / "state.json"
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    orphan = tmp_path / f".state.json.{dead.pid}.deadbeef.tmp"
    live = tmp_path / f".state.json.{os.getppid()}.cafef00d.tmp"
    other = tmp_path / f".other.json.{dead.pid}.deadbeef.tmp"
    for p in (orphan, live, other):
        p.write_text("half")
    state.write_text_atomic(target, "new")
    assert target.read_text() == "new"
    assert not orphan.exists()
    assert live.exists() and other.exists()


def test_sweep_keeps_names_that_are_not_temp_files(tmp_path: Path) -> None:
    keep = tmp_path / ".state.json.notapid.x.tmp"
    keep.write_text("x")
    state.write_text_atomic(tmp_path / "state.json", "new")
    assert keep.exists()


def test_pid_alive_says_true_for_a_process_owned_by_someone_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def denied(pid: int, sig: int) -> None:
        raise PermissionError

    monkeypatch.setattr(state.os, "kill", denied)
    assert state._pid_alive(1)


# -- write_bytes_atomic / rewrite_text ----------------------------------------


def test_write_bytes_atomic_writes_exact_bytes_and_keeps_mode(tmp_path: Path) -> None:
    p = tmp_path / "sub" / "x.plist"
    state.write_bytes_atomic(p, b"\x00\x01binary\n")
    assert p.read_bytes() == b"\x00\x01binary\n"
    os.chmod(p, 0o640)
    state.write_bytes_atomic(p, b"two")
    assert p.read_bytes() == b"two"
    assert stat.S_IMODE(p.stat().st_mode) == 0o640
    state.write_bytes_atomic(p, b"three", mode=0o600)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert _leftovers(p.parent) == []


def test_write_bytes_atomic_crash_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "cache.bin"
    p.write_bytes(b"old")

    def killed(src: Any, dst: Any) -> None:
        raise KeyboardInterrupt("killed mid-write")

    monkeypatch.setattr(state.os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        state.write_bytes_atomic(p, b"new")
    assert p.read_bytes() == b"old"
    assert _leftovers(tmp_path) == []


def test_write_text_atomic_is_byte_identical_to_write_text(tmp_path: Path) -> None:
    text = "ünïcode ✓\r\nwindows line\nlast"
    old, new = tmp_path / "old.txt", tmp_path / "new.txt"
    old.write_text(text, encoding="utf-8")
    state.write_text_atomic(new, text)
    assert new.read_bytes() == old.read_bytes()


def test_rewrite_text_changes_the_file_and_skips_a_missing_one(tmp_path: Path) -> None:
    p = tmp_path / "h.jsonl"
    state.rewrite_text(p, lambda old: "never")
    assert not p.exists()
    p.write_text("1\n2\n3\n4\n")
    state.rewrite_text(p, lambda old: "".join(old.splitlines(True)[2:]))
    assert p.read_text() == "3\n4\n"
    assert _leftovers(tmp_path) == []


def test_rewrite_text_follows_a_replacement_while_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "r.log"
    p.write_text("old\n")
    real_flock = state.fcntl.flock
    swapped: list[bool] = []

    def flock_then_swap(fd: int, op: int) -> None:
        real_flock(fd, op)
        if not swapped and op == state.fcntl.LOCK_EX:
            swapped.append(True)  # another process replaced it while we waited
            (tmp_path / "other").write_text("newer\n")
            (tmp_path / "other").replace(p)

    monkeypatch.setattr(state.fcntl, "flock", flock_then_swap)
    state.rewrite_text(p, str.upper)
    assert p.read_text() == "NEWER\n"


def test_rewrite_text_gives_up_when_the_file_keeps_being_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "v.log"
    p.write_text("x\n")
    monkeypatch.setattr(state, "_same_file", lambda fd, path: False)
    with pytest.raises(OSError, match="kept being replaced"):
        state.rewrite_text(p, str.upper)


_TRIMMER = """
import sys, time
from pathlib import Path
from workgraph import state
path, how = sys.argv[1], sys.argv[2]
for _ in range(100):
    if how == "old":  # read, then replace, without the append lock
        state.write_text_atomic(path, Path(path).read_text())
    else:
        state.rewrite_text(path, lambda old: old)  # a trim that keeps every line
    time.sleep(0.003)
"""


def _append_while_trimming(p: Path, how: str) -> list[str]:
    p.write_text("")
    procs = [_spawn(_APPENDER, str(p), w) for w in ("a", "b")]
    procs.append(_spawn(_TRIMMER, str(p), how))
    _wait_all(procs)
    return p.read_text().splitlines()


def test_rewrite_while_two_processes_append_keeps_every_line(tmp_path: Path) -> None:
    """Before ADR-0102's ``rewrite_text`` the schedule history was trimmed by
    read, then replace, without the append lock: a line appended in between
    was lost."""
    lines = _append_while_trimming(tmp_path / "history.jsonl", "new")
    for who in "ab":
        got = [int(x.split(":")[1]) for x in lines if x.startswith(who)]
        assert got == list(range(1000))


def test_the_old_unlocked_trim_loses_appended_lines(tmp_path: Path) -> None:
    """The reference: the pre-fix trim under the same load drops lines."""
    lines = _append_while_trimming(tmp_path / "history.jsonl", "old")
    assert len(lines) < 2000
