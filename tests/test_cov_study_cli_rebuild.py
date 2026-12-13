# SPDX-License-Identifier: Apache-2.0
"""``study rebuild`` CLI: status, the busy lock, the office-day gate, the
run with its write callback, and the deadline/finish-by maths. Models, the
writer and the office queue are faked; the hub lives in tmp_path."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import signal
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import HubPaths, officequeue
from workgraph.agents.localmodels import hours
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import cli_rebuild as cr
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import rebuild, runner


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv(hours.BACKGROUND_ENV, "0")  # restored after the test
    monkeypatch.delenv(officequeue.STOP_AT_ENV, raising=False)
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _args(**kw: Any) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    cr.add_parsers(p.add_subparsers(dest="c"))
    argv = ["rebuild"]
    for k, v in kw.items():
        flag = "--" + k.replace("_", "-")
        argv += [flag] if v is True else [flag, str(v)]
    return p.parse_args(argv)


def _state(paths: HubPaths, done: dict[str, Any]) -> None:
    rebuild.save(
        paths,
        {"run": "r1", "days": ["2026-11-01", "2026-11-02", "2026-11-03"], "done": done},
    )


# ------------------------------------------------------------------ status
def test_status_empty_text_and_json(paths: HubPaths, capsys: Any) -> None:
    cfg = cfgmod.StudyConfig()
    assert cr._rebuild(_args(status=True), paths, cfg) == 0
    assert "no rebuild yet" in capsys.readouterr().out
    _state(
        paths,
        {
            "2026-11-01": {"status": "rebuilt", "pack": "p1"},
            "2026-11-02": {"status": "kept", "error": "model down"},
        },
    )
    assert cr._rebuild(_args(status=True), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "rebuild r1: 2 of 3 day(s) done, 1 left" in out
    assert "2026-11-01  rebuilt  p1" in out and "model down" in out
    assert "2026-11-03  waiting" in out
    assert cr._rebuild(_args(status=True, json=True), paths, cfg) == 0
    assert json.loads(capsys.readouterr().out)["left"] == ["2026-11-03"]


# ------------------------------------------------------------------ lock / gates
def test_busy_lock_retries_later(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    @contextmanager
    def busy(p: Any) -> Iterator[None]:
        raise rebuild.RebuildBusy("another rebuild runs (pid 7)")
        yield

    monkeypatch.setattr(rebuild, "lock", busy)
    before = signal.getsignal(signal.SIGTERM)
    assert cr._rebuild(_args(), paths, cfgmod.StudyConfig()) == rebuild.RETRY_LATER
    assert "rebuild waits: another rebuild runs" in capsys.readouterr().out
    assert signal.getsignal(signal.SIGTERM) == before


def test_stop_handler_exits_retry_later() -> None:
    with pytest.raises(SystemExit) as exc:
        cr._stop(15, None)
    assert exc.value.code == rebuild.RETRY_LATER


def test_all_done_and_closed_office(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    cfg = cfgmod.StudyConfig()
    _state(
        paths,
        {d: {"status": "rebuilt"} for d in ("2026-11-01", "2026-11-02", "2026-11-03")},
    )
    assert cr._rebuild(_args(), paths, cfg) == 0
    assert "all 3 earlier pack(s) rebuilt in run r1" in capsys.readouterr().out
    _state(paths, {})
    monkeypatch.setattr(officequeue, "office_open", lambda p, now: "a WFH day")
    assert cr._rebuild(_args(), paths, cfg) == rebuild.RETRY_LATER
    assert "rebuild waits: a WFH day" in capsys.readouterr().out


# ------------------------------------------------------------------ run
class _Models:
    def install(self, monkeypatch: pytest.MonkeyPatch, embedder: str) -> None:
        roles = SimpleNamespace(
            writer="w:9b", reviewers=["r1", "r2"], embedder=embedder
        )
        monkeypatch.setattr(study_cli, "_models", lambda p, c: ("rt", roles))
        monkeypatch.setattr(study_cli, "_chat", lambda rt: "chat")
        monkeypatch.setattr(study_cli, "_embedder", lambda rt, m: f"embed:{m}")
        monkeypatch.setattr(study_cli, "can_write", lambda cfg: True)


def test_run_writes_days_and_reports(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _state(paths, {})
    _Models().install(monkeypatch, "e:0.6b")
    office = {"reason": ""}
    monkeypatch.setattr(officequeue, "office_open", lambda p, now: office["reason"])
    monkeypatch.setattr(runner, "load_state", lambda p: {})
    monkeypatch.setattr(runner, "days_to_write", lambda p, c, now: [])
    gen: list[dict[str, Any]] = []

    def generate(*a: Any, **kw: Any) -> str:
        gen.append({"embed": a[4], **kw})
        return "generated"

    monkeypatch.setattr(runner, "generate", generate)
    seen: dict[str, Any] = {}

    def run(p: Any, cfg: Any, data: Any, write: Any, log: Any, **kw: Any) -> Any:
        assert write(dt.date(2026, 11, 1), "pick") == "generated"
        seen.update(kw, open_now=kw["open_reason"]())
        return rebuild.Result(
            rebuilt=["2026-11-01"], left=["2026-11-02"], stopped="model hours closed"
        )

    monkeypatch.setattr(rebuild, "run", run)
    rc = cr._rebuild(
        _args(since="2026-10-01", max_minutes=5), paths, cfgmod.StudyConfig()
    )
    assert rc == rebuild.RETRY_LATER
    out = capsys.readouterr().out
    assert "rebuild 3 day(s): writer w:9b, reviewers r1, r2, embedder e:0.6b" in out
    assert "rebuilt 1, kept old 0, left 1 (model hours closed)" in out
    g = gen[0]
    assert g["embed"] == "embed:e:0.6b" and g["force"] and g["rebuild"]
    assert g["day"] == dt.date(2026, 11, 1) and g["pick"] == "pick"
    assert g["may_run"]() is True
    office["reason"] = "closed"
    assert g["may_run"]() is False
    assert seen["open_now"] == ""
    assert seen["deadline"] > time.monotonic()


def test_run_finishes_without_embedder(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _state(paths, {})
    _Models().install(monkeypatch, "")
    monkeypatch.setattr(officequeue, "office_open", lambda p, now: "")
    monkeypatch.setattr(
        rebuild, "run", lambda *a, **k: rebuild.Result(rebuilt=["x"], kept=["y"])
    )
    assert cr._rebuild(_args(), paths, cfgmod.StudyConfig()) == 0
    out = capsys.readouterr().out
    assert "embedder -" in out and "rebuilt 1, kept old 1, left 0" in out


# ------------------------------------------------------------------ helpers
def test_today_first(paths: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = cfgmod.StudyConfig()
    monkeypatch.setattr(runner, "load_state", lambda p: {"paused": True})
    assert cr._today_first(paths, cfg) == ""
    monkeypatch.setattr(runner, "load_state", lambda p: {})
    monkeypatch.setattr(runner, "days_to_write", lambda p, c, now: ["today"])
    assert cr._today_first(paths, cfg) == "today's pack is written first"
    monkeypatch.setattr(runner, "days_to_write", lambda p, c, now: [])
    assert cr._today_first(paths, cfg) == ""


def test_deadline_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    now = time.monotonic()
    assert 100 * 60 - 5 < cr._deadline(None) - now < 100 * 60 + 5  # type: ignore[operator]
    assert cr._deadline(1) - now < 61
    assert (
        cr._deadline(0) - now > 99 * 60
    )  # 0 means the default  # type: ignore[operator]
    monkeypatch.setenv(officequeue.STOP_AT_ENV, str(time.time() + 600))
    assert cr._deadline(None) is None
    assert cr._deadline(10) is not None


def test_finish_by_takes_the_earliest(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    never = SimpleNamespace(closes_at=lambda now: None)
    monkeypatch.setattr(hours, "load_safe", lambda p: never)
    assert cr._finish_by(paths) is None
    soon = SimpleNamespace(closes_at=lambda now: now + dt.timedelta(seconds=300))
    monkeypatch.setattr(hours, "load_safe", lambda p: soon)
    left = cr._finish_by(paths) - time.monotonic()  # type: ignore[operator]
    assert 290 < left <= 301
    monkeypatch.setenv(officequeue.STOP_AT_ENV, str(time.time() + 60))
    left = cr._finish_by(paths) - time.monotonic()  # type: ignore[operator]
    assert 50 < left <= 61
