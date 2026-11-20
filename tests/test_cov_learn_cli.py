# SPDX-License-Identifier: Apache-2.0
"""``agents learn`` CLI text output paths: scan, list, show, decide, check
--report, status, forget and source list/remove (ADR-0063)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.learn import cli as learn_cli
from workgraph.agents.learn import config as cfg
from workgraph.agents.learn import ledger, report


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _commit(repo: Path, name: str, subject: str) -> str:
    (repo / name).write_text(subject + "\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    (tmp_path / "home" / ".agents").mkdir(parents=True)
    return HubPaths(tmp_path / "home")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "tooling"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev")
    _commit(root, "README.md", "team: initial")
    _git(root, "checkout", "-q", "-b", "mine")
    return root


@pytest.fixture
def plan(tmp_path: Path) -> Path:
    root = tmp_path / "plan"
    root.mkdir()
    (root / "README.md").write_text("| E11 | Jobs | Planned |\n", encoding="utf-8")
    return root


def _run(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    learn_cli.add_learn_parser(parser.add_subparsers(dest="cmd"))
    return learn_cli.cmd_learn(parser.parse_args(["learn", *argv]), paths)


def test_source_add_default_name_list_and_remove(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _run(
            paths,
            "source",
            "add",
            str(repo),
            "--branch",
            "mine",
            "--base",
            "main",
            "--exclude",
            "*.lock",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert out.startswith("source tooling: ")  # name from the folder
    assert _run(paths, "source", "list") == 0
    out = capsys.readouterr().out
    assert "tooling: " in out and "exclude ['*.lock']" in out
    assert "plan_dir: (not set)" in out
    assert _run(paths, "source", "remove", "tooling") == 0
    assert "removed tooling" in capsys.readouterr().out
    assert cfg.load(paths).sources == []
    assert _run(paths, "source", "remove", "tooling") == 1
    assert "no source named tooling" in capsys.readouterr().out


def test_text_round_trip_scan_list_show_decide_check_status_forget(
    paths: HubPaths, repo: Path, plan: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a = _commit(repo, "x.sh", "add x")
    assert (
        _run(
            paths,
            "source",
            "add",
            str(repo),
            "--branch",
            "mine",
            "--base",
            "main",
            "--name",
            "tooling",
        )
        == 0
    )
    assert _run(paths, "source", "plan", str(plan)) == 0
    capsys.readouterr()

    assert _run(paths, "scan") == 0
    out = capsys.readouterr().out
    assert "tooling: 1 new commit(s)" in out and "0/1 decided" in out
    assert "report " in out and report.report_path(paths).is_file()

    assert _run(paths, "list") == 0
    out = capsys.readouterr().out
    assert f"{a[:9]} new" in out and "tooling: add x" in out

    assert _run(paths, "show", a[:9]) == 0
    assert json.loads(capsys.readouterr().out)["sha"] == a
    assert _run(paths, "show", "0000000") == 1
    assert "0000000 not in the ledger" in capsys.readouterr().out

    assert _run(paths, "check") == 1
    out = capsys.readouterr().out
    assert out.startswith("NOT ok: ") and "- " in out and "not decided" in out

    assert _run(paths, "decide", a[:9], "--as", "planned", "--item", "E11") == 0
    assert f"{a[:9]} -> planned E11" in capsys.readouterr().out
    assert (
        _run(paths, "decide", a[:9], "--as", "planned", "--item", "E11", "--json") == 0
    )
    assert json.loads(capsys.readouterr().out) == [{"sha": a, "status": "planned"}]

    report.report_path(paths).unlink()
    assert _run(paths, "check", "--report") == 0
    assert capsys.readouterr().out.startswith("ok: 1/1 decided")
    assert report.report_path(paths).is_file()

    assert _run(paths, "list", "--json") == 0
    assert json.loads(capsys.readouterr().out)[0]["item"] == "E11"

    assert _run(paths, "status") == 0
    out = capsys.readouterr().out
    assert out.startswith("ok: 1/1 decided") and "0 waiting" in out

    # forget refuses a commit still on the branch ...
    assert _run(paths, "forget", "tooling", a[:9]) == 2
    assert "still in" in capsys.readouterr().out
    # ... and drops it once it left
    _git(repo, "commit", "-q", "--amend", "-m", "add x (reworded)")
    assert _run(paths, "forget", "tooling", a[:9]) == 0
    assert f"forgot {a[:9]} add x" in capsys.readouterr().out
    assert ledger.find(ledger.load(paths), a[:9], "tooling") == []


def test_scan_text_reports_errors(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg.add_source(paths, cfg.Source("tooling", str(repo), "nope"))
    assert _run(paths, "scan") == 1
    assert "tooling: ERROR" in capsys.readouterr().out


def test_unknown_command_is_an_error(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    args = argparse.Namespace(learn_command="bogus")
    assert learn_cli.cmd_learn(args, paths) == 2
    assert "unknown learn command bogus" in capsys.readouterr().out
