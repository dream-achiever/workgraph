# SPDX-License-Identifier: Apache-2.0
"""MIT 6.5840 lab runner (ADR-0093 §3): discovery, plans, flaky, progress, CLI."""

from __future__ import annotations

import argparse
import datetime as dt
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_lab
from workgraph.agents.career import config as cfgmod
from workgraph.agents.career import lab_mit as mit

NOW = dt.datetime(2026, 12, 1, 10, 0)

GO_PASS = """=== RUN   TestInitialElection3A
--- PASS: TestInitialElection3A (3.84s)
=== RUN   TestReElection3A
--- PASS: TestReElection3A (6.54s)
PASS
ok  \t6.5840/raft1\t10.4s
"""
GO_FAIL = """=== RUN   TestInitialElection3A
--- FAIL: TestInitialElection3A (5.51s)
    config.go:470: expected one leader, got none
FAIL
exit status 1
FAIL\t6.5840/raft1\t5.6s
"""


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _test_file(pkg: Path, *names: str) -> None:
    pkg.mkdir(parents=True, exist_ok=True)
    body = "".join(f"func {n}(t *testing.T) {{}}\n" for n in names)
    (pkg / "x_test.go").write_text(f"package p\n{body}", encoding="utf-8")


def _clone_2026(root: Path) -> Path:
    src = root / "src"
    _test_file(src / "raft1", "TestInitialElection3A")
    (src / "raftapi").mkdir(parents=True)
    (src / "Makefile").write_text(
        "mr:\n\tcd mr; go test -v -race $(RUN)\nraft1:\n\tcd raft1 && go test\n"
        "kvraft1:\n\tcd kvraft1\nrsm1:\n\tcd kvraft1/rsm\n",
        encoding="utf-8",
    )
    return root


def _clone_old(root: Path) -> Path:
    src = root / "src"
    _test_file(src / "raft", "TestInitialElection3A", "TestBasicAgree3B")
    _test_file(src / "kvraft", "TestBasic4A")
    _test_file(src / "kvsrv", "TestBasic")
    (src / "main").mkdir(parents=True)
    (src / "main" / "test-mr.sh").write_text("#!/bin/bash\n")
    return root


class FakeRun:
    def __init__(self, outs: list[tuple[str, int]]) -> None:
        self.outs, self.calls = list(outs), []  # type: list[Any]

    def __call__(self, argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, kw))
        out, code = self.outs.pop(0)
        return subprocess.CompletedProcess(argv, code, out, "")


# --------------------------------------------------------------- discover


def test_2026_layout_uses_the_makefile(tmp_path: Path) -> None:
    root = _clone_2026(tmp_path / "6.5840")
    p = mit.plan(root, mit.find("3a"))
    assert p.argv == ["make", "RUN=-run 3A", "raft1"] and p.mode == "make"
    assert p.cwd == root / "src"
    assert mit.plan(root, mit.find("mr")).argv == ["make", "mr"]
    assert mit.plan(root, mit.find("4a")).argv == ["make", "RUN=-run 4A", "rsm1"]
    assert mit.plan(root, mit.find("3b"), run_pattern="Backup").argv[1] == (
        "RUN=-run Backup"
    )


def test_old_layout_discovers_packages(tmp_path: Path) -> None:
    root = _clone_old(tmp_path / "old")
    p = mit.plan(root, mit.find("3b"), race=True)
    assert p.cwd == root / "src" / "raft" and p.mode == "go"
    assert p.argv == ["go", "test", "-count=1", "-v", "-race", "-run", "3B"]
    assert mit.plan(root, mit.find("mr")).argv == ["bash", "test-mr.sh"]
    assert mit.plan(root, mit.find("kvsrv")).argv == ["go", "test", "-count=1", "-v"]
    assert mit.plan(root, mit.find("4a")).cwd == root / "src" / "kvraft"
    with pytest.raises(ValueError, match="no tests for 3c"):
        mit.plan(root, mit.find("3c"))  # no 3C tests in this clone
    with pytest.raises(ValueError, match="no tests for 5a"):
        mit.plan(root, mit.find("5a"))


def test_glob_skips_folders_without_matching_tests(tmp_path: Path) -> None:
    root = tmp_path / "r"
    (root / "src" / "raft").mkdir(parents=True)  # no tests
    _test_file(root / "src" / "raft1", "TestFigure83C")
    assert mit.package_dir(root, mit.find("3c")) == root / "src" / "raft1"
    assert mit.package_dir(root, mit.find("3a")) is None


# -------------------------------------------------------------------- run


def test_parse_output_and_flaky() -> None:
    ok = mit.parse_output(GO_PASS, 0)
    assert ok.ok and ok.passed == ["TestInitialElection3A", "TestReElection3A"]
    bad = mit.parse_output(GO_FAIL, 1)
    assert not bad.ok and bad.failed == ["TestInitialElection3A"]
    assert not mit.parse_output(GO_FAIL, 0).ok  # a FAIL line wins over exit 0
    assert mit.summary([ok, ok]) == "pass"
    assert mit.summary([ok, bad]) == "flaky"
    assert mit.summary([bad]) == "fail"


def test_run_once_disables_test_cache_and_handles_timeout(tmp_path: Path) -> None:
    fake = FakeRun([(GO_PASS, 0)])
    a = mit.run_once(mit.Plan(["go", "test"], tmp_path, "go"), fake)
    assert a.ok and fake.calls[0][1]["env"]["GOFLAGS"] == "-count=1"

    def slow(argv: list[str], **kw: Any) -> Any:
        raise subprocess.TimeoutExpired(argv, 1)

    assert not mit.run_once(mit.Plan(["go"], tmp_path, "go"), slow).ok


def test_progress_root_and_record(paths: HubPaths, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="setup DIR"):
        mit.root_of(paths)
    root = mit.set_root(paths, _clone_old(tmp_path / "c"))
    assert mit.root_of(paths) == root
    p = mit.plan(root, mit.find("3a"))
    good, bad = mit.parse_output(GO_PASS, 0), mit.parse_output(GO_FAIL, 1)
    row = mit.record(paths, mit.find("3a"), p, [good, bad], NOW)
    assert row["last"]["result"] == "flaky" and "passed_at" not in row
    row = mit.record(paths, mit.find("3a"), p, [good], NOW)
    assert row["passed_at"] and row["runs"] == 3
    assert any(line.startswith("3a     passed") for line in mit.list_lines(paths))


# -------------------------------------------------------------------- CLI


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    cli_lab.add_parsers(p.add_subparsers(dest="career_command"))
    return p.parse_args(argv)


def test_cli_setup_and_repeat_run(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = cfgmod.CareerConfig()
    root = _clone_2026(tmp_path / "6.5840")
    assert cli_lab.cmd_lab(_parse(["lab", "mit", "setup", str(root)]), paths, cfg) == 0
    assert "runnable labs: mr, 3a" in capsys.readouterr().out
    fake = FakeRun([(GO_PASS, 0), (GO_FAIL, 1), (GO_PASS, 0)])
    args = _parse(["lab", "mit", "run", "3a", "--repeat", "3"])
    rc = cli_lab.cmd_lab(args, paths, cfg, fake, lambda: NOW)
    out = capsys.readouterr().out
    assert rc == 1 and "result: flaky (2/3 runs passed)" in out
    assert "failed: TestInitialElection3A" in out
    assert len(fake.calls) == 3
    assert mit.load(paths)["labs"]["3a"]["last"]["failed_tests"] == [
        "TestInitialElection3A"
    ]
    with pytest.raises(ValueError, match="repeat"):
        cli_lab.cmd_lab(
            _parse(["lab", "mit", "run", "3a", "--repeat", "0"]), paths, cfg
        )
