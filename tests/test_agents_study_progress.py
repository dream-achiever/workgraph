# SPDX-License-Identifier: Apache-2.0
"""`study progress`: is the pack writer alive and how far along (ADR-0077)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import threading
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import background, progress, runner
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study.config import study_dir

DAY = dt.date(2026, 11, 20)
LOG = """
=== 2026-11-20T12:03:44
[12:03:48] outline: Design an ATM (lld) with w; 0 note(s)
[12:04:41] answer 1/4: What are the main components?
[12:06:43]   1 reviewer claim(s) rejected by w
[12:08:41] answer 2/4: How is the PIN secured?

=== 2026-11-20T12:09:17
[12:09:34] outline: Design an ATM (lld) resumed from the last run
[12:09:34] answer 2/4: How is the PIN secured?
[12:11:34] answer 3/4: Cash withdrawal flow?
[12:12:34]   revising after 2 confirmed issue(s)
"""


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _setup(paths: HubPaths, done: int = 2, now: dt.datetime | None = None) -> None:
    qs = [{"q": f"q{i}"} for i in range(4)]
    runner.save_partial(
        paths,
        DAY,
        {
            "concept": "Design an ATM",
            "role": "lld",
            "outline": {"questions": qs},
            "answers": [{"a": i} for i in range(done)],
        },
    )
    log = background.log_path(paths)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(LOG, encoding="utf-8")
    if now:
        t = (now - dt.timedelta(seconds=30)).timestamp()
        os.utime(log, (t, t))


def _hold_lock(paths: HubPaths) -> tuple[threading.Event, threading.Event]:
    """Hold the writer lock from another thread (flock is per open file)."""
    held, release = threading.Event(), threading.Event()

    def run() -> None:
        with runner._generation_lock(paths):
            held.set()
            release.wait(5)

    threading.Thread(target=run, daemon=True).start()
    assert held.wait(5)
    return held, release


def test_idle_without_partial(paths: HubPaths) -> None:
    snap = progress.snapshot(paths)
    assert not snap.running
    assert progress.describe(snap) == ["writer: idle (no pack being written)"]


def test_stopped_writer_says_it_resumes(paths: HubPaths) -> None:
    _setup(paths)
    snap = progress.snapshot(paths)
    assert (snap.done, snap.total, snap.concept) == (2, 4, "Design an ATM")
    (line,) = progress.describe(snap)
    assert "stopped" in line and "2/4 answers" in line and "resumes" in line


def test_running_snapshot_step_eta_models_pid(paths: HubPaths) -> None:
    now = dt.datetime(2026, 11, 20, 12, 13, 34)
    _setup(paths, now=now)
    _, release = _hold_lock(paths)
    try:
        snap = progress.snapshot(
            paths, now=now, loaded=lambda: [{"name": "gpt-oss:20b"}]
        )
    finally:
        release.set()
    assert snap.running and snap.pid == os.getpid()
    assert snap.step == "answer 3/4: Cash withdrawal flow?"
    assert snap.step_started == dt.datetime(2026, 11, 20, 12, 11, 34)
    # last run: answer 2 at 12:09:34, answer 3 at 12:11:34 -> 120 s each
    assert snap.per_answer_s == 120
    # 2 left * 120 s, 120 s already into answer 3
    assert snap.eta_s == 120
    assert snap.loaded == ["gpt-oss:20b"]
    assert 25 <= (snap.idle_s or 0) <= 35 and not snap.stalled
    text = "\n".join(progress.describe(snap, now=now))
    assert "running (pid" in text and "2/4 answers" in text
    assert "(for 2m00s)" in text and "gpt-oss:20b" in text and "2m00s left" in text
    data = snap.to_json()
    assert data["eta_seconds"] == 120 and data["answers_total"] == 4


def test_stalled_when_log_quiet_too_long(paths: HubPaths) -> None:
    now = dt.datetime(2026, 11, 20, 13, 0)
    _setup(paths)
    t = (now - dt.timedelta(seconds=progress.STALL_SECONDS + 60)).timestamp()
    os.utime(background.log_path(paths), (t, t))
    _, release = _hold_lock(paths)
    try:
        snap = progress.snapshot(paths, now=now, loaded=lambda: [])
    finally:
        release.set()
    assert snap.stalled
    text = "\n".join(progress.describe(snap, now=now))
    assert "STALLED?" in text and "ollama ps" in text and "none right now" in text


def test_loaded_failure_is_not_fatal(paths: HubPaths) -> None:
    _setup(paths)

    def boom() -> list[dict[str, str]]:
        raise RuntimeError("Ollama not reachable")

    _, release = _hold_lock(paths)
    try:
        snap = progress.snapshot(paths, loaded=boom)
    finally:
        release.set()
    assert snap.running and snap.loaded == []
    assert snap.runtime_error == "Ollama not reachable"
    assert "Ollama did not answer" in progress.memory(snap)


def test_midnight_crossing_and_ago() -> None:
    steps = progress._steps(
        DAY, ["[23:59:00] answer 1/2: a", "[00:01:00] answer 2/2: b"]
    )
    assert steps[1][0] - steps[0][0] == dt.timedelta(minutes=2)
    assert [progress.ago(x) for x in (None, 5, 125, 3700)] == [
        "-",
        "5s",
        "2m05s",
        "1h01m",
    ]


def test_lock_records_pid(paths: HubPaths) -> None:
    with runner._generation_lock(paths):
        lock = study_dir(paths) / ".generate.lock"
        assert lock.read_text().strip() == str(os.getpid())


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    study_cli.add_study_parser(sub)
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


def test_cli_progress_json_and_text(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup(paths)
    assert _cli(paths, "progress", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["running"] is False and data["answers_done"] == 2
    assert _cli(paths, "progress", "--follow") == 0  # not running: last lines, exit
    out = capsys.readouterr().out
    assert "stopped" in out and "| [12:12:34]   revising" in out


def test_cli_follow_streams_and_exits_when_writer_ends(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup(paths)
    monkeypatch.setattr(study_cli, "_snapshot", lambda p: progress.snapshot(p))
    _, release = _hold_lock(paths)
    log = background.log_path(paths)

    def writer() -> None:
        import time

        time.sleep(0.15)
        with log.open("a") as fh:
            fh.write("[12:14:00] answer 4/4: last one\n")
        time.sleep(0.25)
        release.set()

    threading.Thread(target=writer, daemon=True).start()
    rc = _cli(paths, "progress", "-f", "--interval", "0.05", "--heartbeat", "0.1")
    out = capsys.readouterr().out
    assert rc == 0
    assert "answer 4/4: last one" in out
    assert "still working" in out
    assert "writer finished" in out


def test_status_shows_writer_line(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup(paths)

    def no_models(*_: object) -> None:
        raise RuntimeError("no runtime in tests")

    monkeypatch.setattr(study_cli, "_models", no_models)
    assert _cli(paths, "status") == 0
    assert "writer: stopped with Design an ATM (lld) unfinished" in (
        capsys.readouterr().out
    )
    assert _cli(paths, "status", "--json") == 0
    assert json.loads(capsys.readouterr().out)["writer"]["answers_done"] == 2
