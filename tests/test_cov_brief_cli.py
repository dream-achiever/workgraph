# SPDX-License-Identifier: Apache-2.0
"""``agents brief`` CLI paths: run output modes, status text, repo/slot lists,
schedule install/uninstall/print/status with launchctl faked (ADR-0062)."""

from __future__ import annotations

import argparse
import json
import plistlib
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.brief import cli as brief_cli
from workgraph.agents.brief import config as cfg
from workgraph.agents.brief import runner, schedule


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


@pytest.fixture
def launchctl(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Fake launchctl and a darwin platform: record calls, never touch launchd."""
    import workgraph.daemon as daemon
    import workgraph.platform as platform

    calls: list[tuple[str, str]] = []

    class Darwin:
        name = "darwin"

    monkeypatch.setattr(platform, "get_platform", lambda: Darwin())
    monkeypatch.setattr(
        daemon, "_launchctl_bootout", lambda *, label: calls.append(("bootout", label))
    )
    monkeypatch.setattr(
        daemon,
        "_launchctl_bootstrap",
        lambda plist, *, label: calls.append(("bootstrap", str(plist))),
    )
    monkeypatch.setattr(daemon, "launch_agent_loaded", lambda *, label: False)
    return calls


def _call(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    brief_cli.add_brief_parser(parser.add_subparsers(dest="command"))
    return brief_cli.cmd_brief(parser.parse_args(["brief", *argv]), paths)


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def test_default_command_is_run_and_reports_skip(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[Any] = []

    def fake_now(p: HubPaths, *, use_model: bool) -> runner.RunResult:
        seen.append(("now", use_model))
        return runner.RunResult(status="skipped", reason="no repos configured")

    monkeypatch.setattr(runner, "run_now", fake_now)
    # no sub-command: brief_command is None -> run
    assert _call(paths) == 0
    out = capsys.readouterr().out
    assert "brief skipped: no repos configured" in out
    assert seen == [("now", True)]


def test_scheduled_run_json(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[bool] = []

    def fake_scheduled(p: HubPaths, *, use_model: bool) -> runner.RunResult:
        seen.append(use_model)
        return runner.RunResult(
            status="written", path="/x/brief.md", slots=["morning"], counts={"a": 2}
        )

    monkeypatch.setattr(runner, "run_scheduled", fake_scheduled)
    assert _call(paths, "run", "--scheduled", "--no-model", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "written" and data["slots"] == ["morning"]
    assert seen == [False]


def test_run_print_shows_the_written_brief(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    brief = tmp_path / "brief.md"
    brief.write_text("# Brief\n- item one\n", encoding="utf-8")
    monkeypatch.setattr(
        runner,
        "run_now",
        lambda p, *, use_model: runner.RunResult(
            status="written",
            path=str(brief),
            counts={"blocked": 1, "unpushed": 2},
            summary="small:4b",
        ),
    )
    assert _call(paths, "run", "--print") == 0
    out = capsys.readouterr().out
    assert f"brief written: {brief} (3 item(s); summary: small:4b)" in out
    assert "- item one" in out


def test_status_text_with_and_without_repos(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        schedule, "status", lambda p: {"installed": False, "loaded": False}
    )
    assert _call(paths, "status") == 0
    out = capsys.readouterr().out
    assert "no repos: `workgraph agents brief repo add" in out
    assert "slot morning" in out and "next slot:" in out
    assert "schedule: installed=False loaded=False" in out
    assert "output: " in out and "brief.md" in out

    repo = _repo(tmp_path)
    cfg.add_repo(paths, repo, branch="feat")
    cfg.add_repo(paths, _repo(tmp_path / "second"))
    from workgraph.agents.brief import slots

    state = slots.load_state(paths)
    state["last_run"] = {"at": "2026-11-20T08:00", "slots": ["morning"]}
    state["last_skip"] = {"reason": "user away"}
    slots.save_state(paths, state)
    assert _call(paths, "status") == 0
    out = capsys.readouterr().out
    assert "(branch feat)" in out and "(checked-out branch)" in out
    assert 'last_run: {"at": "2026-11-20T08:00"' in out
    assert 'last_skip: {"reason": "user away"}' in out


def test_repo_add_list_remove(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path)
    assert _call(paths, "repo", "add", str(repo), "--project", "proj") == 0
    assert "brief covers 1 repo(s)" in capsys.readouterr().out
    assert _call(paths, "repo", "list") == 0
    assert "(checked-out branch)" in capsys.readouterr().out
    assert _call(paths, "repo", "remove", str(repo)) == 0
    assert f"removed {repo}" in capsys.readouterr().out
    assert cfg.load_config(paths).repos == []


def test_slot_set_list_remove(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _call(
            paths,
            "slot",
            "set",
            "lunch",
            "--days",
            "fri",
            "--from",
            "12:00",
            "--to",
            "13:00",
        )
        == 0
    )
    assert "slot lunch: fri 12:00-13:00" in capsys.readouterr().out
    assert _call(paths, "slot", "list") == 0
    assert "lunch\tfri\t12:00-13:00" in capsys.readouterr().out
    assert _call(paths, "slot", "remove", "lunch") == 0
    assert "removed slot lunch" in capsys.readouterr().out
    assert _call(paths, "slot", "remove", "lunch") == 1
    assert "no slot named lunch" in capsys.readouterr().out
    assert "lunch" not in [s.name for s in cfg.load_config(paths).slots]


def test_schedule_print_install_status_uninstall(
    paths: HubPaths,
    launchctl: list[tuple[str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _call(paths, "schedule", "print") == 0
    data = plistlib.loads(capsys.readouterr().out.encode())
    assert data["Label"] == schedule.LABEL

    assert _call(paths, "schedule", "install") == 0
    out = capsys.readouterr().out
    plist = schedule.plist_file(paths)
    assert plist.is_file() and str(paths.home) in str(plist)
    assert "installed" in out and "checks every 30 min" in out
    assert [c[0] for c in launchctl] == ["bootout", "bootstrap"]

    assert _call(paths, "schedule", "status") == 0
    assert json.loads(capsys.readouterr().out) == {"installed": True, "loaded": False}

    assert _call(paths, "schedule", "uninstall") == 0
    assert "removed the brief schedule" in capsys.readouterr().out
    assert not plist.exists()
    assert _call(paths, "schedule", "uninstall") == 0
    assert "no brief schedule installed" in capsys.readouterr().out
