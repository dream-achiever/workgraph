# SPDX-License-Identifier: Apache-2.0
"""The leads board restarts on new code when its LaunchAgent runs it.

Before this, the LaunchAgent started ``leads serve`` once and kept the
same process for days, so board fixes in the source never reached the
pinned tab (a 10 Dec process still served 14 Dec fixes' old page).
"""

from __future__ import annotations

import os
import socket
import threading
import time
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career.leads import serve


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _bump(path: Path, text: str) -> None:
    path.write_text(text)
    later = time.time() + 5
    os.utime(path, (later, later))


# ---------------------------------------------------------------- stamp


def test_code_files_are_the_loaded_workgraph_modules() -> None:
    files = serve.code_files()
    assert Path(serve.__file__).resolve() in files
    assert all("workgraph" in str(f) for f in files)


def test_rules_data_beside_the_code_is_watched() -> None:
    from workgraph.agents.career.leads import goal

    goal.skipped_role("x", [])  # loads the module that reads keywords.toml
    rules = Path(goal.__file__).resolve().parent / "keywords.toml"
    assert rules in serve.code_files()


def test_an_edited_toml_is_a_change_without_compiling(tmp_path: Path) -> None:
    f = tmp_path / "keywords.toml"
    f.write_text("a = 1\n")
    stamp = serve.code_stamp([f])
    _bump(f, "a = 2\n")
    assert serve.code_changed(stamp) is True


def test_unchanged_code_is_not_a_change(tmp_path: Path) -> None:
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    stamp = serve.code_stamp([f])
    assert serve.code_changed(stamp) is False


def test_an_edited_file_that_compiles_is_a_change(tmp_path: Path) -> None:
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    stamp = serve.code_stamp([f])
    _bump(f, "x = 2\n")
    assert serve.code_changed(stamp) is True


def test_a_half_saved_file_that_does_not_compile_waits(tmp_path: Path) -> None:
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    stamp = serve.code_stamp([f])
    _bump(f, "def broken(:\n")
    assert serve.code_changed(stamp) is False  # no restart into a crash loop
    _bump(f, "x = 3\n")
    assert serve.code_changed(stamp) is True


def test_a_deleted_file_is_a_change(tmp_path: Path) -> None:
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    stamp = serve.code_stamp([f])
    f.unlink()
    assert serve.code_changed(stamp) is True


# ---------------------------------------------------------------- who restarts


def test_restart_is_on_only_under_the_board_launchagent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
    assert serve.under_board_agent() is False  # terminal run: unchanged
    monkeypatch.setenv("XPC_SERVICE_NAME", "com.apple.Terminal")
    assert serve.under_board_agent() is False
    monkeypatch.setenv("XPC_SERVICE_NAME", serve.LABEL)
    assert serve.under_board_agent() is True


def _run_serve(paths: HubPaths, port: int, **kw: object) -> threading.Thread:
    t = threading.Thread(
        target=serve.serve,
        args=(paths, port),
        kwargs={"log": lambda m: None, **kw},
        daemon=True,
    )
    t.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    return t


def test_serve_stops_when_its_code_changes_under_the_agent(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "board_code.py"
    f.write_text("x = 1\n")
    monkeypatch.setattr(serve, "code_files", lambda: [f])
    msgs: list[str] = []
    port = _free_port()
    t = threading.Thread(
        target=serve.serve,
        args=(paths, port),
        kwargs={
            "log": msgs.append,
            "restart_on_code_change": True,
            "check_every": 0.05,
        },
        daemon=True,
    )
    t.start()
    time.sleep(0.3)
    assert t.is_alive()  # nothing changed: keeps serving
    _bump(f, "x = 2\n")
    t.join(timeout=5)
    assert not t.is_alive()  # returned, so launchd KeepAlive starts new code
    assert any("code changed" in m for m in msgs)


def test_serve_in_a_terminal_never_stops_on_code_change(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "board_code.py"
    f.write_text("x = 1\n")
    monkeypatch.setattr(serve, "code_files", lambda: [f])
    monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
    port = _free_port()
    t = _run_serve(paths, port, check_every=0.05)
    _bump(f, "x = 2\n")
    time.sleep(0.4)
    assert t.is_alive()  # today's behaviour for a foreground run
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) == 0
