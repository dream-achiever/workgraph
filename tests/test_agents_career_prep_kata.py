# SPDX-License-Identifier: Apache-2.0
"""Career katas (ADR-0081): built-in data, start, test runs, grading."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_prep, kata, mock, review
from workgraph.agents.career import config as cfgmod

NOW = dt.datetime(2026, 11, 27, 10, 0)

LRU = """
from collections import OrderedDict


class LRUCache:
    def __init__(self, capacity):
        if not isinstance(capacity, int) or capacity <= 0:
            raise ValueError("capacity")
        self.cap, self.d = capacity, OrderedDict()

    def get(self, key):
        if key not in self.d:
            return None
        self.d.move_to_end(key)
        return self.d[key]

    def put(self, key, value):
        self.d[key] = value
        self.d.move_to_end(key)
        if len(self.d) > self.cap:
            self.d.popitem(last=False)

    def __len__(self):
        return len(self.d)
"""


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    cli_prep.add_parsers(p.add_subparsers(dest="career_command"))
    return p.parse_args(argv)


def test_builtin_katas_have_problem_starter_and_tests() -> None:
    names = {k.name for k in kata.all_katas()}
    assert {"lru-cache", "rate-limiter", "parking-lot"} <= names
    for k in kata.all_katas():
        files = {p.name for p in k.path.iterdir()}
        assert {"PROBLEM.md", "solution.py.tmpl", "test_solution.py.tmpl"} <= files
        assert k.minutes > 0 and k.title and k.summary


def test_unknown_kata_names_the_known_ones() -> None:
    with pytest.raises(ValueError, match="lru-cache"):
        kata.load("nope")


def test_start_copies_files_and_records_the_clock(tmp_path: Path) -> None:
    dest = tmp_path / "k"
    meta = kata.start(kata.load("lru-cache"), dest, 30, NOW)
    assert {p.name for p in dest.iterdir()} == {
        "PROBLEM.md",
        "solution.py",
        "test_solution.py",
        "kata.json",
    }
    assert meta["minutes"] == 30
    assert meta["deadline"] == "2026-11-27T10:30:00"
    assert kata.read_meta(dest)["kata"] == "lru-cache"
    with pytest.raises(ValueError, match="not empty"):
        kata.start(kata.load("lru-cache"), dest, None, NOW)


def test_default_dir_never_reuses_a_folder(paths: HubPaths) -> None:
    first = kata.default_dir(paths, "lru-cache", NOW.date())
    assert first.name == "lru-cache-2026-11-27"
    first.mkdir(parents=True)
    assert kata.default_dir(paths, "lru-cache", NOW.date()).name.endswith("-2")


def test_read_meta_refuses_a_plain_folder(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="kata start"):
        kata.read_meta(tmp_path)


@pytest.mark.parametrize(
    ("line", "want"),
    [
        ("3 passed in 0.1s", (3, 0, 0)),
        ("2 failed, 7 passed in 0.2s", (7, 2, 0)),
        ("1 failed, 1 passed, 2 errors in 1s", (1, 1, 2)),
        ("1 error in 0.1s", (0, 0, 1)),
        ("no tests ran", (0, 0, 0)),
    ],
)
def test_parse_counts(line: str, want: tuple[int, int, int]) -> None:
    got = kata.parse_counts(f"....\n{line}\n")
    assert (got["passed"], got["failed"], got["errors"]) == want


def test_run_tests_with_a_fake_runner(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(cmd: list[str], **kw: Any) -> Any:
        calls.append(cmd)
        assert kw["cwd"] == tmp_path and kw["timeout"] == kata.TIMEOUT
        return subprocess.CompletedProcess(cmd, 1, "1 failed, 4 passed in 0.1s\n", "")

    got = kata.run_tests(tmp_path, run)
    assert calls[0][1:4] == ["-m", "pytest", "-q"]
    assert (got["passed"], got["failed"], got["total"], got["ok"]) == (4, 1, 5, False)

    def slow(cmd: list[str], **kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd, 1)

    assert kata.run_tests(tmp_path, slow)["ok"] is False


def test_real_run_starter_fails_and_solution_passes(tmp_path: Path) -> None:
    dest = tmp_path / "k"
    kata.start(kata.load("lru-cache"), dest, None, NOW)
    starter = kata.run_tests(dest)
    assert starter["ok"] is False and starter["passed"] == 0 and starter["failed"] > 0
    (dest / "solution.py").write_text(LRU, encoding="utf-8")
    done = kata.run_tests(dest)
    assert done["ok"] is True and done["failed"] == 0 and done["passed"] >= 8


def test_candidate_code_skips_tests_and_caps(tmp_path: Path) -> None:
    (tmp_path / "solution.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "test_solution.py").write_text("SECRET = 1\n", encoding="utf-8")
    code = kata.candidate_code(tmp_path)
    assert "# file: solution.py" in code and "SECRET" not in code
    (tmp_path / "big.py").write_text("y" * 500, encoding="utf-8")
    assert kata.candidate_code(tmp_path, cap=100).endswith("# ... (cut)")


def test_session_is_a_one_turn_lld_mock() -> None:
    meta = {"kata": "lru-cache", "title": "LRU cache", "minutes": 45}
    s = kata.session(meta, "problem text", "code text", "senior", "lld")
    assert s.kind == "lld" and s.minutes == 45
    assert [t["who"] for t in s.turns] == ["interviewer", "candidate"]
    assert s.turns[1]["text"] == "code text"
    assert s.question.source == "kata:lru-cache"


def test_result_row_time_against_limit() -> None:
    meta = {"kata": "lru-cache", "started": "2026-11-27T09:00:00", "minutes": 45}
    tests = {"passed": 8, "failed": 1, "errors": 0, "total": 9, "ok": False}
    row = kata.result_row(meta, tests, 50.0, NOW, {"id": "m1", "overall": 6.5})
    assert row["in_time"] is False and row["passed"] == 8 and row["tests_ok"] is False
    assert row["mock"] == "m1" and row["overall"] == 6.5 and row["weak"] == []
    assert kata.elapsed_minutes(meta, NOW) == 60.0


def _fake_chat(scores: dict[str, float]) -> Any:
    def chat(model: str, system: str, user: str, tokens: int) -> str:
        lines = [{"id": k, "score": v, "reason": "r"} for k, v in scores.items()]
        return json.dumps({"lines": lines, "strong": ["s"], "fix": ["f"]})

    return chat


def test_cli_start_then_check_grades_and_schedules_weak_lines(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career import cli

    dest = tmp_path / "work"
    cfg = cfgmod.CareerConfig()
    assert (
        cli_prep.HANDLERS["kata"](
            _parse(["kata", "start", "lru-cache", "--dir", str(dest)]), paths, cfg
        )
        == 0
    )
    (dest / "solution.py").write_text(LRU, encoding="utf-8")
    scores = {"entities": 8.0, "patterns": 7.0, "concurrency": 3.0, "code": 8.0}
    installed = [{"name": "qwen3.5:9b", "size": 9}, {"name": "gemma4:12b", "size": 12}]
    monkeypatch.setattr(
        cli, "try_models", lambda p, c: (_fake_chat(scores), "qwen3.5:9b", installed)
    )
    assert (
        cli_prep.HANDLERS["kata"](_parse(["kata", "check", str(dest)]), paths, cfg) == 0
    )
    row = kata.history(paths)[-1]
    assert row["tests_ok"] is True and row["kata"] == "lru-cache"
    assert row["weak"] == ["concurrency"] and row["overall"] == 6.5
    mocks = mock.history(paths, "lld")
    assert mocks[-1]["id"] == row["mock"]
    assert f"mock:{row['mock']}:concurrency" in review.load(paths)["items"]


def test_cli_check_no_judge_saves_tests_only(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career import cli

    def boom(*a: Any) -> Any:
        raise AssertionError("no model with --no-judge")

    monkeypatch.setattr(cli, "try_models", boom)
    dest = tmp_path / "work"
    kata.start(kata.load("parking-lot"), dest, None, NOW)
    args = _parse(["kata", "check", str(dest), "--no-judge"])
    assert cli_prep.HANDLERS["kata"](args, paths, cfgmod.CareerConfig()) == 0
    row = kata.history(paths)[-1]
    assert row["tests_ok"] is False and "mock" not in row
    assert mock.history(paths) == []
