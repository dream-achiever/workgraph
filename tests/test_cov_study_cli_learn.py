# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents study`` learning commands (``cli_learn``, ADR-0077 §16-18).

Every model, quiz, schedule and ``open`` call is faked; the hub lives in
tmp_path.
"""

from __future__ import annotations

import argparse
import builtins
import datetime as dt
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_learn, learn, mastery, models, quiz, runner, srs
from workgraph.agents.study import config as cfgmod

ROLES = models.Roles("writer:9b", "reviewer:4b", "embed:0.6b", judge="judge:7b")


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


@pytest.fixture
def cfg() -> cfgmod.StudyConfig:
    return cfgmod.StudyConfig()


class FakeBase:
    """Stands in for ``workgraph.agents.study.cli`` (the base module)."""

    JOB = "study"

    def __init__(self, *, mains: bool = True, models_error: Exception | None = None):
        self.mains = mains
        self.models_error = models_error
        self.roles = ROLES
        self.logs: list[str] = []
        self.scheduled: list[str] = []

    def _models(self, paths: HubPaths, cfg: Any) -> tuple[Any, models.Roles]:
        if self.models_error is not None:
            raise self.models_error
        return object(), self.roles

    def _chat(self, rt: Any) -> Any:
        return lambda *a, **k: {"text": ""}

    def _log(self, msg: str) -> None:
        self.logs.append(msg)

    def on_mains(self, cfg: Any = None) -> bool:
        return self.mains

    def _schedule(self, args: argparse.Namespace, paths: HubPaths, cfg: Any) -> int:
        self.scheduled.append(args.action)
        return 0


@pytest.fixture
def base(monkeypatch: pytest.MonkeyPatch) -> FakeBase:
    fb = FakeBase()
    monkeypatch.setattr(cli_learn, "_base", lambda: fb)
    return fb


def _inputs(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> None:
    it: Iterator[str] = iter(answers)

    def fake_input(prompt: str = "") -> str:
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr(builtins, "input", fake_input)


def _item(key: str = "2026-11-20-atm#1", title: str = "ATM") -> dict[str, Any]:
    return {
        "key": key,
        "from_title": title,
        "from_day": "2026-11-20",
        "q": {"q": "Why a ledger?", "tldr": "audit", "answer_md": "Because\nlogs"},
    }


def _ns(**kw: Any) -> argparse.Namespace:
    return argparse.Namespace(**kw)


# --- parsers ---------------------------------------------------------------


def test_add_parsers_registers_every_handler() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    cli_learn.add_parsers(sub)
    a = parser.parse_args(["review", "k#1", "got"])
    assert (a.cmd, a.key, a.rating) == ("review", "k#1", "got")
    a = parser.parse_args(["eval", "run", "--calls", "3"])
    assert (a.action, a.calls, a.on_battery) == ("run", 3, False)
    a = parser.parse_args(["init", "--yes", "--pull"])
    assert a.yes and a.pull and not a.no_open
    assert set(cli_learn.HANDLERS) >= {"quiz", "today", "mock", "eval", "init"}


# --- small helpers -----------------------------------------------------------


def test_next_uses_next_days_or_box() -> None:
    assert cli_learn._next({"next_days": 4, "box": 0}) == 4
    assert cli_learn._next({"box": 1}) == srs.INTERVALS[1]


def test_ask_collects_until_blank_and_skips_leading_blanks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inputs(monkeypatch, ["", "one", "two", "", "ignored"])
    assert cli_learn._ask("Q?") == "one\ntwo"
    assert "Q?" in capsys.readouterr().out


def test_ask_stops_at_skip_and_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    _inputs(monkeypatch, ["a", "skip", "more"])
    assert cli_learn._ask("Q") == "a\nskip"
    _inputs(monkeypatch, ["only"])
    assert cli_learn._ask("Q") == "only"


def test_show_answer_cuts_long_text(capsys: pytest.CaptureFixture[str]) -> None:
    cli_learn._show_answer({"tldr": "short", "answer_md": "x" * 30}, limit=10)
    out = capsys.readouterr().out
    assert "In one line: short" in out
    assert out.rstrip().endswith("...")
    cli_learn._show_answer({"answer_md": "fine"})
    out = capsys.readouterr().out
    assert "In one line" not in out and "fine" in out and "..." not in out


def test_self_rate_records_ratings_and_handles_errors(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_rate(p: HubPaths, key: str, word: str, day: dt.date) -> dict[str, Any]:
        if word == "bad":
            raise ValueError("rating must be got, shaky or missed")
        return {"rating": word, "next_days": 3, "gaps": ["hashing"]}

    monkeypatch.setattr(learn, "rate", fake_rate)
    items = [_item("a#1"), _item("a#2"), _item("a#3")]
    # item1: rated; item2: Enter skips; item3: bad word
    _inputs(monkeypatch, ["", "got", "", "", "", "bad"])
    assert cli_learn._self_rate(paths, items, dt.date(2026, 12, 1)) == 1
    out = capsys.readouterr().out
    assert "next review in 3 day(s)" in out
    assert "basics to learn first: hashing" in out
    assert "rating must be" in out


def test_self_rate_stops_on_eof(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _inputs(monkeypatch, [])
    assert cli_learn._self_rate(paths, [_item()], dt.date(2026, 12, 1)) == 0
    _inputs(monkeypatch, [""])  # answer shown, then EOF at the rating
    assert cli_learn._self_rate(paths, [_item()], dt.date(2026, 12, 1)) == 0


# --- quiz / today / review / report ---------------------------------------


def test_quiz_without_items_raises(
    paths: HubPaths, cfg: cfgmod.StudyConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quiz, "pick", lambda *a: [])
    with pytest.raises(ValueError, match="nothing to quiz"):
        cli_learn._quiz(_ns(n=2), paths, cfg)


def test_quiz_reports_average_and_ctrl_c(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(quiz, "pick", lambda *a: [_item()])
    monkeypatch.setattr(quiz, "run", lambda *a, **k: [{"score": 6}, {"score": 8}])
    assert cli_learn._quiz(_ns(n=0), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "grader: writer:9b" in out and "2 answered, average 7.0/10" in out

    def boom(*a: Any, **k: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(quiz, "run", boom)
    assert cli_learn._quiz(_ns(n=1), paths, cfg) == 0
    assert "stopped" in capsys.readouterr().out


def test_today_nothing_due(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(learn, "today_items", lambda *a: [])
    assert cli_learn._today(_ns(n=3, rate=False), paths, cfg) == 0
    assert "nothing to practise today" in capsys.readouterr().out


def test_today_rate_mode_self_rates(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(learn, "today_items", lambda *a: [_item()])
    monkeypatch.setattr(cli_learn, "_self_rate", lambda *a: 1)
    assert cli_learn._today(_ns(n=1, rate=True), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Today: 1 question(s), about 2 minutes." in out and "1 rated" in out


def test_today_falls_back_to_self_rating_without_model(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base.models_error = RuntimeError("ollama down")
    monkeypatch.setattr(learn, "today_items", lambda *a: [_item()])
    monkeypatch.setattr(cli_learn, "_self_rate", lambda *a: 0)
    assert cli_learn._today(_ns(n=1, rate=False), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "no local model to grade (ollama down)" in out and "0 rated" in out


def test_today_grades_with_model(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: dict[str, Any] = {}

    def fake_run(*a: Any, **k: Any) -> list[dict[str, Any]]:
        seen.update(k)
        return [{"score": 5}, {"score": 9}]

    monkeypatch.setattr(learn, "today_items", lambda *a: [_item(), _item()])
    monkeypatch.setattr(quiz, "run", fake_run)
    assert cli_learn._today(_ns(n=2, rate=False), paths, cfg) == 0
    assert seen["mode"] == "today"
    assert "2 answered, average 7.0/10" in capsys.readouterr().out

    def boom(*a: Any, **k: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(quiz, "run", boom)
    assert cli_learn._today(_ns(n=2, rate=False), paths, cfg) == 0
    assert "stopped" in capsys.readouterr().out
    monkeypatch.setattr(quiz, "run", lambda *a, **k: [])
    assert cli_learn._today(_ns(n=2, rate=False), paths, cfg) == 0
    assert "answered" not in capsys.readouterr().out


def test_review_with_key(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(ValueError, match="give a rating"):
        cli_learn._review(_ns(key="k#1", rating=None, n=5), paths, cfg)
    monkeypatch.setattr(
        learn, "rate", lambda *a: {"rating": "shaky", "next_days": 2, "box": 0}
    )
    assert cli_learn._review(_ns(key="k#1", rating="shaky", n=5), paths, cfg) == 0
    assert "k#1: shaky; next review in 2 day(s)" in capsys.readouterr().out


def test_review_due_items(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(learn, "today_items", lambda *a: [])
    assert cli_learn._review(_ns(key=None, rating=None, n=5), paths, cfg) == 0
    assert "nothing due to review" in capsys.readouterr().out
    monkeypatch.setattr(learn, "today_items", lambda *a: [_item()])
    monkeypatch.setattr(cli_learn, "_self_rate", lambda *a: 1)
    assert cli_learn._review(_ns(key=None, rating=None, n=0), paths, cfg) == 0
    assert "1 rated" in capsys.readouterr().out


def test_report_text_and_json(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(learn, "report", lambda p, d, n: {"days": n, "attempts": 2})
    monkeypatch.setattr(learn, "report_lines", lambda r: [f"over {r['days']} days"])
    assert cli_learn._report(_ns(days=0, json=False), paths, cfg) == 0
    assert "over 1 days" in capsys.readouterr().out
    assert cli_learn._report(_ns(days=3, json=True), paths, cfg) == 0
    assert json.loads(capsys.readouterr().out) == {"days": 3, "attempts": 2}


# --- mock ----------------------------------------------------------------


@pytest.fixture
def mock_env(monkeypatch: pytest.MonkeyPatch, base: FakeBase) -> dict[str, list[Any]]:
    rec: dict[str, list[Any]] = {"log": [], "weak": [], "observed": [], "graded": []}
    monkeypatch.setattr(learn, "mock_items", lambda p, n: [_item("a#1", "ATM")])
    monkeypatch.setattr(quiz, "variant", lambda chat, model, q: "Why ledgers, really?")
    monkeypatch.setattr(learn, "follow_up", lambda *a: "And on failover?")
    monkeypatch.setattr(
        quiz,
        "grade",
        lambda *a, **k: {"score": 3, "missed": ["idempotency"], "misconception": "x"},
    )
    monkeypatch.setattr(quiz, "flag_basics", lambda *a: ["hashing"])
    monkeypatch.setattr(learn, "note_weak", lambda *a: rec["weak"].append(a[1]))
    monkeypatch.setattr(learn, "append_log", lambda p, row: rec["log"].append(row))
    monkeypatch.setattr(
        mastery, "observe_key", lambda *a: rec["observed"].append(a[1:4])
    )
    monkeypatch.setattr(srs, "graded", lambda *a, **k: rec["graded"].append(a[1:3]))
    monkeypatch.setattr(srs, "next_days", lambda *a: 1)
    return rec


def test_mock_without_packs_raises(
    paths: HubPaths, cfg: cfgmod.StudyConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(learn, "mock_items", lambda p, n: [])
    with pytest.raises(ValueError, match="no packs yet"):
        cli_learn._mock(_ns(n=4, minutes=20), paths, cfg)


def test_mock_full_round_with_follow_up(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    mock_env: dict[str, list[Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _inputs(monkeypatch, ["a ledger", "", "replicas", ""])
    assert cli_learn._mock(_ns(n=1, minutes=5), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Why ledgers, really?" in out
    assert "Follow-up: And on failover?" in out
    assert "Score 3.0/10 · next review in 1 day(s)" in out
    assert "  - idempotency" in out and "Wrong mental model: x" in out
    assert "Basics to learn first: hashing" in out
    assert "Mock done: 1 answered, average 3.0/10" in out
    assert "Weak (back in spaced review" in out and "ATM" in out
    row = mock_env["log"][0]
    assert row["mode"] == "mock" and row["grades"] == [3, 3]
    assert row["follow_up"] == "And on failover?"
    assert mock_env["observed"] == [("a#1", 3, "mock")]
    assert mock_env["weak"] == ["a#1", "a#1"]
    assert mock_env["graded"] == [("a#1", 3)]


def test_mock_skip_and_no_follow_up_answer(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    mock_env: dict[str, list[Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        learn, "mock_items", lambda p, n: [_item("a#1"), _item("a#2", "Cache")]
    )
    monkeypatch.setattr(quiz, "variant", lambda *a: "")  # keeps the original
    monkeypatch.setattr(
        quiz, "grade", lambda *a, **k: {"score": 8, "missed": [], "misconception": ""}
    )
    monkeypatch.setattr(quiz, "flag_basics", lambda *a: [])
    # Q1 skipped; Q2 answered, follow-up skipped
    _inputs(monkeypatch, ["skip", "answer", "", "skip"])
    assert cli_learn._mock(_ns(n=2, minutes=5), paths, cfg) == 0
    out = capsys.readouterr().out
    assert out.count("Why a ledger?") == 2
    assert "Mock done: 1 answered, average 8.0/10" in out
    assert "Weak" not in out
    assert mock_env["log"][0]["grades"] == [8]


def test_mock_input_ends_and_time_up(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    mock_env: dict[str, list[Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _inputs(monkeypatch, [])
    assert cli_learn._mock(_ns(n=1, minutes=5), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "no answer: stopped" in out and "Mock done" not in out

    clock = iter([0.0, 10_000.0])
    monkeypatch.setattr(cli_learn.time, "monotonic", lambda: next(clock))
    assert cli_learn._mock(_ns(n=1, minutes=1), paths, cfg) == 0
    assert "time is up" in capsys.readouterr().out


def test_mock_ctrl_c(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    mock_env: dict[str, list[Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def boom(prompt: str = "") -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(builtins, "input", boom)
    assert cli_learn._mock(_ns(n=1, minutes=5), paths, cfg) == 0
    assert "stopped" in capsys.readouterr().out


# --- eval ----------------------------------------------------------------


class FakeRT:
    label = "Fake"

    def __init__(self, installed: list[dict[str, Any]] | None = None) -> None:
        self._installed = installed if installed is not None else []

    def version(self) -> str:
        return "1.0"

    def installed(self) -> list[dict[str, Any]]:
        return self._installed


@pytest.fixture
def evals_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from workgraph.agents.localmodels import backend
    from workgraph.agents.study import evals

    rec: dict[str, Any] = {"steps": []}
    monkeypatch.setattr(backend, "make_runtime", lambda p: FakeRT())
    monkeypatch.setattr(models, "chat_models", lambda inst: ["m1", "m2"])

    def fake_step(paths: Any, chat: Any, names: Any, calls: int, log: Any, **k: Any):
        rec["steps"].append((names, calls, k["first"], k["stop"]()))
        return 2

    monkeypatch.setattr(evals, "step", fake_step)
    monkeypatch.setattr(evals, "report", lambda p, names: [f"report {names}"])
    monkeypatch.setattr(evals, "load", lambda p: {})
    monkeypatch.setattr(evals, "load_cases", lambda p: [])
    monkeypatch.setattr(evals, "pending", lambda *a: rec.get("pending", []))
    return rec


def test_eval_names_from_flag_or_runtime() -> None:
    assert cli_learn.eval_names(FakeRT(), " a, ,b ") == ["a", "b"]
    inst = [{"name": "qwen3.5:9b"}, {"name": "qwen3-embedding:0.6b"}]
    assert "qwen3.5:9b" in cli_learn.eval_names(FakeRT(inst), None)


def test_eval_show(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    evals_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    base.roles = models.Roles("w", "r", "e", judge="j", benched=("old",))
    args = _ns(action="show", models=None, calls=0, on_battery=False)
    assert cli_learn._eval(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "report ['m1', 'm2']" in out
    assert "in use: writer w, judge j" in out and "benched old" in out
    assert evals_env["steps"] == []


def test_eval_run_on_battery_refused(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    evals_env: dict[str, Any],
) -> None:
    base.mains = False
    args = _ns(action="run", models="m1", calls=0, on_battery=False)
    with pytest.raises(ValueError, match="on battery"):
        cli_learn._eval(args, paths, cfg)


def test_eval_run_in_office_queue_with_work_left(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    evals_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents import officequeue

    monkeypatch.setattr(officequeue, "stop_at_env", lambda: 0.0)  # long past
    evals_env["pending"] = ["x", "y"]
    args = _ns(action="run", models="m1", calls=0, on_battery=False)
    assert cli_learn._eval(args, paths, cfg) == officequeue.RETRY_LATER
    out = capsys.readouterr().out
    assert "2 measurement(s) run" in out
    assert "2 measurement(s) left: the office queue goes on later" in out
    names, calls, first, stopped = evals_env["steps"][0]
    assert names == ["m1"] and calls == 10**6 and first == "judge:7b" and stopped


def test_eval_run_stop_rules(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    evals_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents import officequeue

    monkeypatch.setattr(officequeue, "stop_at_env", lambda: None)
    args = _ns(action="run", models="m1", calls=3, on_battery=False)
    assert cli_learn._eval(args, paths, cfg) == 0
    assert evals_env["steps"][-1][1:] == (3, "judge:7b", False)

    # on battery with --on-battery: never stopped for power
    base.mains = False
    args = _ns(action="run", models="m1", calls=1, on_battery=True)
    assert cli_learn._eval(args, paths, cfg) == 0
    assert evals_env["steps"][-1][3] is False

    # power lost mid-run: stop() says stop
    flips = iter([True, False])
    base.on_mains = lambda cfg=None: next(flips)  # type: ignore[method-assign]
    args = _ns(action="run", models="m1", calls=1, on_battery=False)
    assert cli_learn._eval(args, paths, cfg) == 0
    assert evals_env["steps"][-1][3] is True

    # office queue, nothing left: no retry
    base.on_mains = lambda cfg=None: True  # type: ignore[method-assign]
    monkeypatch.setattr(officequeue, "stop_at_env", lambda: 1e12)
    args = _ns(action="run", models="m1", calls=0, on_battery=False)
    assert cli_learn._eval(args, paths, cfg) == 0
    assert "left" not in capsys.readouterr().out


def test_eval_in_background(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    evals_env: dict[str, Any],
) -> None:
    cfg.auto_eval = False
    assert cli_learn.eval_in_background(paths, cfg) is False
    cfg.auto_eval = True
    assert cli_learn.eval_in_background(paths, cfg) is False  # nothing pending
    evals_env["pending"] = ["case"]
    assert cli_learn.eval_in_background(paths, cfg) is True
    _names, calls, first, stopped = evals_env["steps"][-1]
    assert calls == cli_learn.EVAL_CALLS_PER_TICK and first == "judge:7b"
    assert stopped is False


def test_judge_empty_when_no_models(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    fb = FakeBase(models_error=OSError("no"))
    import unittest.mock

    with unittest.mock.patch.object(cli_learn, "_base", lambda: fb):
        assert cli_learn._judge(paths, cfg) == ""
    fb2 = FakeBase()
    with unittest.mock.patch.object(cli_learn, "_base", lambda: fb2):
        assert cli_learn._judge(paths, cfg) == "judge:7b"


# --- export --------------------------------------------------------------


def test_export_anki_default_path_and_markdown_out(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[tuple[str, Path]] = []
    monkeypatch.setattr(learn, "export_anki", lambda p, o: seen.append(("a", o)) or 4)
    monkeypatch.setattr(
        learn, "export_markdown", lambda p, o: seen.append(("m", o)) or 2
    )
    assert cli_learn._export(_ns(format="anki", out=None), paths, cfg) == 0
    out = capsys.readouterr().out
    want = cfgmod.study_dir(paths) / "export-anki.txt"
    assert seen[-1] == ("a", want)
    assert f"4 question(s) -> {want}" in out and "Anki: File > Import" in out
    target = tmp_path / "all.md"
    assert cli_learn._export(_ns(format="markdown", out=str(target)), paths, cfg) == 0
    out = capsys.readouterr().out
    assert seen[-1] == ("m", target) and "Anki" not in out


def test_export_real_markdown_empty(
    paths: HubPaths, cfg: cfgmod.StudyConfig, tmp_path: Path
) -> None:
    out = tmp_path / "e.md"
    assert cli_learn._export(_ns(format="markdown", out=str(out)), paths, cfg) == 0


# --- doctor --------------------------------------------------------------


@pytest.fixture
def doctor_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, base: FakeBase
) -> dict[str, Any]:
    from workgraph.agents.localmodels import backend, policy
    from workgraph.agents.study import doctor

    state: dict[str, Any] = {
        "rt": FakeRT(
            [
                {"name": "qwen3.5:9b"},
                {"name": "gemma3:4b"},
                {"name": "llama3.2:3b"},
                {"name": "qwen3-embedding:0.6b"},
            ]
        )
    }
    monkeypatch.setattr(backend, "make_runtime", lambda p: state["rt"])
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(True, False, "?"))
    monkeypatch.setattr(doctor, "ram_gb", lambda: 16)
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    return state


def test_doctor_rows_and_exit_code(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    doctor_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = cli_learn.doctor_rows(paths, cfg)
    names = {r.name for r in rows}
    assert {"model runtime", "chat models", "embedding model"} <= names
    code = cli_learn._doctor(_ns(), paths, cfg)
    out = capsys.readouterr().out
    assert "model runtime" in out
    assert code == (1 if any(r.state == "fail" for r in rows) else 0)


def test_doctor_rows_runtime_down(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    doctor_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Down(FakeRT):
        def installed(self) -> list[dict[str, Any]]:
            raise OSError("connection refused")

        def version(self) -> str:
            raise OSError("connection refused")

    doctor_env["rt"] = Down()
    rows = cli_learn.doctor_rows(paths, cfg)
    rt_row = next(r for r in rows if r.name == "model runtime")
    assert rt_row.state == "fail"
    assert cli_learn._doctor(_ns(), paths, cfg) == 1


def test_doctor_rows_no_chat_models(
    paths: HubPaths, cfg: cfgmod.StudyConfig, doctor_env: dict[str, Any]
) -> None:
    doctor_env["rt"] = FakeRT([])
    rows = cli_learn.doctor_rows(paths, cfg)
    chat = next(r for r in rows if r.name == "chat models")
    assert chat.state == "fail"


# --- confirm / prompt ------------------------------------------------------


def test_confirm_and_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cli_learn._confirm("go?", True) is True
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert cli_learn._confirm("go?", False) is False
    assert cli_learn._prompt("x", "dflt", False) == "dflt"
    assert cli_learn._prompt("x", "dflt", True) == "dflt"
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    _inputs(monkeypatch, ["Yes"])
    assert cli_learn._confirm("go?", False) is True
    _inputs(monkeypatch, ["no"])
    assert cli_learn._confirm("go?", False) is False
    _inputs(monkeypatch, [])
    assert cli_learn._confirm("go?", False) is False
    _inputs(monkeypatch, ["  "])
    assert cli_learn._prompt("x", "dflt", False) == "dflt"
    _inputs(monkeypatch, ["given"])
    assert cli_learn._prompt("x", "dflt", False) == "given"
    _inputs(monkeypatch, [])
    assert cli_learn._prompt("x", "dflt", False) == "dflt"


# --- sample pack / init ------------------------------------------------------


def _fake_render(made: list[Path], pdf: bool) -> Any:
    def render(d: Path, paths: Any, log: Any, publish: bool = True) -> None:
        made.append(d)
        (d / ("study.pdf" if pdf else "index.html")).write_text("x", encoding="utf-8")

    return render


def test_sample_pack_writes_bundled_json(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[Path] = []
    monkeypatch.setattr(runner, "render_pack", _fake_render(made, pdf=True))
    d = cli_learn.sample_pack(paths, print)
    assert d.parent == cfgmod.study_dir(paths) / "sample"
    assert d.name.endswith("-sample")
    assert json.loads((d / "pack.json").read_text("utf-8"))
    assert made == [d]


def test_init_yes_installs_schedule_and_opens_sample(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    doctor_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.study import doctor

    runs: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: runs.append(cmd))
    monkeypatch.setattr(doctor, "recommend", lambda ram: ("qwen3.5:9b", "new:1b"))
    monkeypatch.setattr(runner, "render_pack", _fake_render([], pdf=True))
    monkeypatch.setattr(cli_learn.shutil, "which", lambda n: None)
    args = _ns(yes=True, pull=True, no_open=False)
    assert cli_learn._init(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "1/5 Checking this Mac" in out and "5/5 A sample pack" in out
    assert f"saved {cfgmod.config_path(paths)}" in out
    assert ["workgraph", "agents", "models", "pull", "new:1b"] in runs
    assert runs[-1][0] == "/usr/bin/open" and runs[-1][1].endswith("study.pdf")
    assert base.scheduled == ["install"]
    assert cfgmod.config_path(paths).is_file()


def test_init_no_terminal_keeps_defaults_and_skips(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    doctor_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.localmodels import backend
    from workgraph.agents.study import doctor

    class Down(FakeRT):
        def installed(self) -> list[dict[str, Any]]:
            raise RuntimeError("down")

    runs: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: runs.append(cmd))
    monkeypatch.setattr(doctor, "recommend", lambda ram: ("need:9b",))
    monkeypatch.setattr(runner, "render_pack", _fake_render([], pdf=False))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    rows = cli_learn.doctor_rows(paths, cfg)  # before the runtime goes down
    monkeypatch.setattr(cli_learn, "doctor_rows", lambda p, c: rows)
    monkeypatch.setattr(backend, "make_runtime", lambda p: Down())
    roles_before = list(cfg.roles)
    args = _ns(yes=False, pull=False, no_open=True)
    assert cli_learn._init(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "to install: workgraph agents models install need:9b" in out
    assert "later: workgraph agents study schedule install" in out
    assert "index.html" in out
    assert runs == [] and base.scheduled == []
    assert cfg.roles == roles_before


def test_init_all_models_present(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    doctor_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.study import doctor

    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: None)
    monkeypatch.setattr(doctor, "recommend", lambda ram: ("qwen3.5:9b",))
    monkeypatch.setattr(runner, "render_pack", _fake_render([], pdf=False))
    assert cli_learn._init(_ns(yes=True, pull=False, no_open=True), paths, cfg) == 0
    assert "recommended models installed: qwen3.5:9b" in capsys.readouterr().out


# --- rate-url / flag -------------------------------------------------------


def test_rate_url_rates(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(learn, "parse_rate_url", lambda u: ("k#1", "got"))
    monkeypatch.setattr(learn, "rate", lambda *a: {"next_days": 7, "box": 0})
    assert cli_learn._rate_url(_ns(url="workgraph-study://rate/x"), paths, cfg) == 0
    assert "got: next review in 7 day(s)" in capsys.readouterr().out


def test_rate_url_signin_link_opens_pages(
    paths: HubPaths, cfg: cfgmod.StudyConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import cli_site
    from workgraph.agents.study import siteindex_signin_queue as squeue

    seen: list[int] = []
    monkeypatch.setattr(cli_site, "open_from_link", lambda p, c, n: seen.append(n) or 0)
    assert cli_learn._rate_url(_ns(url=f" {squeue.OPEN_LINK} "), paths, cfg) == 0
    assert seen == [squeue.OPEN_N]


def test_rate_url_flag_link_and_flag_command(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    base: FakeBase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.study import flags

    calls: list[tuple[str, str, bool]] = []
    rendered: list[Path] = []
    monkeypatch.setattr(
        flags,
        "flag",
        lambda p, packs, key, note, clear: calls.append((key, note, clear)),
    )

    def render(d: Path, p: Any, log: Any, publish: bool = True) -> None:
        rendered.append(d)
        raise OSError("no browser")

    monkeypatch.setattr(runner, "render_pack", render)
    url = flags.flag_url("2026-11-20-atm#3")
    assert cli_learn._rate_url(_ns(url=url), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "flagged 2026-11-20-atm#3: re-checked first" in out
    assert calls == [("2026-11-20-atm#3", "", False)]
    assert rendered[-1] == runner.packs_dir(paths) / "2026-11-20-atm"

    args = _ns(key="2026-11-20-atm#3", note="wrong", clear=True)
    assert cli_learn._flag(args, paths, cfg) == 0
    assert "flag removed from 2026-11-20-atm#3" in capsys.readouterr().out
    assert calls[-1] == ("2026-11-20-atm#3", "wrong", True)
