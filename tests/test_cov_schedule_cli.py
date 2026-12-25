# SPDX-License-Identifier: Apache-2.0
"""``agents schedule`` CLI: add options, list, run, dispatch, status, logs,
install/uninstall and remedies, with launchctl and the runner faked (ADR-0065)."""

from __future__ import annotations

import argparse
import contextlib
import json
import plistlib
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import cli as scli
from workgraph.agents.schedule import launchd, remedies, runner
from workgraph.agents.schedule.model import (
    Job,
    Step,
    load_jobs,
    load_state,
    save_jobs,
    save_state,
)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


@pytest.fixture
def launchctl(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every launchctl call is recorded; ``print`` reports a loaded agent."""
    seen: list[list[str]] = []

    def fake(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        if argv[0] == "print":
            return subprocess.CompletedProcess(
                argv, 0, "state = waiting\nlast exit code = 0\n", ""
            )
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(launchd, "_launchctl", fake)
    return seen


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    scli.add_schedule_parser(parser.add_subparsers(dest="command"))
    return scli.cmd_schedule(parser.parse_args(["schedule", *argv]), paths)


def _job(name: str = "j") -> Job:
    return Job(name, [Step(["echo", "hi"])], every_minutes=5)


# ---- add / list ------------------------------------------------------------------
def test_add_every_option_and_list_text(
    paths: HubPaths, launchctl: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _cli(
            paths,
            "add",
            "full",
            "--step",
            "echo a",
            "--timeout",
            "42",
            "--every",
            "15",
            "--on",
            "wake",
            "--days",
            "Monday, tue",
            "--requires",
            "network",
            "--ensure",
            "open -a VPN",
            "--ensure-wait",
            "2",
            "--retry",
            "7",
            "--expects",
            "~/out/*.md",
            "--writes",
            "~/out/x.md",
            "--notify",
            "always",
            "--advise",
            "--disabled",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert out.startswith("added job full: every 15 min; on wake; days mon,tue;")
    assert "requires network" in out and "DISABLED" in out
    assert "developer step" in out and "schedule install" in out
    job = load_jobs(paths)["full"]
    assert job.steps[0].timeout_s == 42 and job.ensure == ["open", "-a", "VPN"]
    assert (job.ensure_wait_minutes, job.retry_minutes) == (2, 7)
    assert job.expects == ["~/out/*.md"] and job.writes == ["~/out/x.md"]
    assert job.notify == "always" and job.advise and not job.enabled

    # replacing the job, dispatcher now installed: no todo line
    launchd.plist_file(paths).parent.mkdir(parents=True)
    launchd.plist_file(paths).write_text("<plist/>")
    assert _cli(paths, "add", "full", "--step", "echo b", "--at", "08:00") == 0
    out = capsys.readouterr().out
    assert out.startswith("replaced job full: at 08:00") and "developer step" not in out

    save_jobs(
        paths,
        {**load_jobs(paths), "cw": Job("cw", [Step(["ls"], cwd="/tmp")], at=["09:00"])},
    )
    assert _cli(paths, "list") == 0
    out = capsys.readouterr().out
    assert "full: at 08:00\n    echo b" in out
    assert "cw: at 09:00\n    ls  (in /tmp)" in out
    assert _cli(paths, "list", "--json") == 0
    assert set(json.loads(capsys.readouterr().out)) == {"full", "cw"}


def test_list_empty(paths: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    assert _cli(paths, "list") == 0
    assert "no jobs (workgraph agents schedule add" in capsys.readouterr().out


# ---- run / dispatch -------------------------------------------------------------
@pytest.mark.parametrize(
    ("status", "code"), [("ok", 0), ("review", 3), ("deferred", 75), ("failed", 1)]
)
def test_run_maps_status_to_exit_code(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: str,
    code: int,
) -> None:
    save_jobs(paths, {"j": _job()})
    seen: list[dict[str, Any]] = []

    def fake_run_job(
        p: HubPaths, job: Job, *, force: bool, reason: str
    ) -> runner.RunReport:
        seen.append({"job": job.name, "force": force, "reason": reason})
        return runner.RunReport(job=job.name, status=status, started="2026-11-20")

    monkeypatch.setattr(runner, "run_job", fake_run_job)
    assert _cli(paths, "run", "j", "--force") == code
    assert f"# Job `j`: {status}" in capsys.readouterr().out
    assert seen == [{"job": "j", "force": True, "reason": "manual"}]


def test_run_json_unknown_job_and_busy(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "run", "nope") == 2
    assert "no job 'nope'" in capsys.readouterr().out
    save_jobs(paths, {"j": _job()})
    monkeypatch.setattr(
        runner,
        "run_job",
        lambda p, job, *, force, reason: runner.RunReport(job.name, "ok", "t"),
    )
    assert _cli(paths, "run", "j", "--json") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"

    @contextlib.contextmanager
    def busy(p: HubPaths) -> Iterator[bool]:
        yield False

    monkeypatch.setattr(runner, "machine_lock", busy)
    assert _cli(paths, "run", "j") == 75
    assert "another job is running" in capsys.readouterr().out


def test_dispatch_text_and_json(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str | None] = []
    result = {
        "status": "ok",
        "events": ["login", "wake"],
        "runs": [
            {"job": "j", "status": "ok", "reason": "every 5 min"},
            {"job": "k", "status": "failed"},
        ],
    }

    def fake_dispatch(p: HubPaths, *, only: str | None) -> dict[str, Any]:
        seen.append(only)
        return result

    monkeypatch.setattr(runner, "dispatch", fake_dispatch)
    assert _cli(paths, "dispatch", "--only", "j") == 0
    out = capsys.readouterr().out
    assert "events: login, wake; 2 job(s) ran" in out
    assert "- j: ok (every 5 min)" in out and "- k: failed ()" in out
    assert _cli(paths, "dispatch", "--json") == 0
    assert json.loads(capsys.readouterr().out) == result
    assert seen == ["j", None]
    result["events"], result["runs"] = [], []
    assert _cli(paths, "dispatch") == 0
    assert "events: none; 0 job(s) ran" in capsys.readouterr().out


# ---- status / logs / remove -------------------------------------------------------
def test_status_text_json_and_unknown(
    paths: HubPaths, launchctl: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    save_jobs(paths, {"a": _job("a"), "b": _job("b"), "c": _job("c")})
    state = load_state(paths)
    state["jobs"] = {
        "a": {"last_status": "ok", "last_start": "2026-11-20T09:00", "last_exit": 0},
        "b": {"last_status": "deferred", "last_skip_reason": "no network"},
    }
    save_state(paths, state)
    assert _cli(paths, "status") == 0
    out = capsys.readouterr().out
    assert "dispatcher com.workgraph.agents-schedule: NOT installed, loaded" in out
    assert ", last exit 0" in out
    assert "a: ok, last start 2026-11-20T09:00, last exit 0" in out
    assert "b: deferred, last skip: no network" in out
    assert "c: never ran" in out
    assert launchctl[0][0] == "print"

    assert _cli(paths, "status", "a", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert list(data["jobs"]) == ["a"] and data["dispatcher"]["loaded"] is True
    assert _cli(paths, "status", "zzz") == 2
    assert "no job 'zzz'" in capsys.readouterr().out


def test_status_says_disabled_not_never_ran_for_a_job_turned_off(
    paths: HubPaths, launchctl: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    off, old = _job("off"), _job("old")
    off.enabled = old.enabled = False
    off.writes = old.writes = ["~/out.txt"]
    save_jobs(paths, {"off": off, "old": old, "on": _job("on")})
    state = load_state(paths)
    state["jobs"] = {"old": {"last_status": "ok", "last_start": "2026-11-20T09:00"}}
    save_state(paths, state)
    assert _cli(paths, "status") == 0
    out = capsys.readouterr().out
    assert "off: disabled; contract (1 output(s)): not checked, disabled" in out
    assert "old: ok (disabled), last start 2026-11-20T09:00" in out
    # a job turned off owes no output: not BROKEN (health ignores it too)
    assert "contract (1 output(s)): not checked, disabled" in out.split("old: ")[1]
    assert "contract BROKEN" not in out
    assert "on: never ran" in out and "off: never ran" not in out


def test_status_of_a_disabled_job_whose_last_run_failed_leads_with_disabled(
    paths: HubPaths, launchctl: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """It read ``failed (disabled)``: an old failure looked like a failed job."""
    off = _job("off")
    off.enabled = False
    save_jobs(paths, {"off": off})
    state = load_state(paths)
    state["jobs"] = {
        "off": {
            "last_status": "failed",
            "last_start": "2026-12-19T11:11",
            "last_exit": 2,
        }
    }
    save_state(paths, state)
    assert _cli(paths, "status") == 0
    out = capsys.readouterr().out
    assert "off: disabled (its last run failed), last start 2026-12-19T11:11" in out
    assert "failed (disabled)" not in out


def test_status_when_launchctl_is_missing(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def missing(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("launchctl")

    monkeypatch.setattr(launchd, "_launchctl", missing)
    assert _cli(paths, "status") == 0
    assert "NOT installed, not loaded" in capsys.readouterr().out


def test_logs_report_tail_and_none(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    save_jobs(paths, {"j": _job()})
    assert _cli(paths, "logs", "j") == 0
    assert "no runs yet for j" in capsys.readouterr().out
    rep = runner.report_file(paths, "j")
    rep.parent.mkdir(parents=True)
    rep.write_text("# Job `j`: ok\n")
    log = runner.log_file(paths, "j")
    log.parent.mkdir(parents=True)
    log.write_text("".join(f"line {n}\n" for n in range(10)))
    assert _cli(paths, "logs", "j", "--lines", "3") == 0
    out = capsys.readouterr().out
    assert "# Job `j`: ok" in out
    assert "line 7\nline 8\nline 9" in out and "line 6" not in out
    log.unlink()
    assert _cli(paths, "logs", "j") == 0
    out = capsys.readouterr().out
    assert "# Job `j`: ok" in out and "no runs yet" not in out
    assert _cli(paths, "logs", "nope") == 2


# ---- install / uninstall ----------------------------------------------------------
class _Platform:
    def __init__(self, name: str) -> None:
        self.name = name


def test_install_print_only(
    paths: HubPaths, launchctl: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "install", "--print") == 0
    data = plistlib.loads(capsys.readouterr().out.encode())
    assert data["Label"] == launchd.LABEL
    assert launchctl == [] and not launchd.plist_file(paths).exists()


def test_install_refuses_off_macos(
    paths: HubPaths,
    launchctl: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import workgraph.platform as platform

    monkeypatch.setattr(platform, "get_platform", lambda: _Platform("linux"))
    assert _cli(paths, "install") == 2
    assert "macOS-only" in capsys.readouterr().out
    assert launchctl == [] and not launchd.plist_file(paths).exists()


def test_install_with_brief_migration_then_uninstall(
    paths: HubPaths,
    launchctl: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import workgraph.platform as platform
    from workgraph.agents.brief import schedule as brief_schedule

    monkeypatch.setattr(platform, "get_platform", lambda: _Platform("darwin"))
    brief_plist = brief_schedule.plist_file(paths)
    brief_plist.parent.mkdir(parents=True)
    brief_plist.write_text("<plist/>")
    removed: list[HubPaths] = []

    def fake_uninstall(p: HubPaths) -> bool:
        removed.append(p)
        brief_plist.unlink()
        return True

    monkeypatch.setattr(brief_schedule, "uninstall", fake_uninstall)
    assert _cli(paths, "install", "--migrate-brief") == 0
    out = capsys.readouterr().out
    assert "added built-in job brief" in out
    assert f"removed the brief's own LaunchAgent {brief_schedule.LABEL}" in out
    assert "installed " in out and "jobs: 1" in out
    assert launchd.plist_file(paths).is_file() and removed == [paths]
    assert [a[0] for a in launchctl] == ["bootout", "bootstrap"]

    assert _cli(paths, "uninstall") == 0
    assert "removed the dispatcher LaunchAgent" in capsys.readouterr().out
    assert _cli(paths, "uninstall") == 0
    assert "dispatcher was not installed" in capsys.readouterr().out


# ---- remedies ---------------------------------------------------------------------
def test_remedies_table_and_json(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    remedies.remedies_file(paths).write_text(
        json.dumps(
            {
                "remedies": [
                    {
                        "name": "mine",
                        "match": "boom",
                        "remedy": "restart it",
                        "repair": "pull-model:qwen3.5:4b",
                    },
                ]
            }
        )
    )
    assert _cli(paths, "remedies") == 0
    out = capsys.readouterr().out
    first = out.splitlines()[0]
    assert first == "mine (user) [repair: pull-model:qwen3.5:4b]: restart it"
    assert "(built-in)" in out
    assert _cli(paths, "remedies", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["source"] == "user" and rows[-1]["source"] == "built-in"
    assert _cli(paths, "remedies", "--match", "BOOM happened", "--json") == 0
    found = json.loads(capsys.readouterr().out)
    assert found["name"] == "mine" and found["repair_allowed"] is True
    assert _cli(paths, "remedies", "--match", "zzz-nothing", "--json") == 1
    assert capsys.readouterr().out.strip() == "null"


def test_bad_remedies_file_is_an_error(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    remedies.remedies_file(paths).write_text("{bad")
    assert _cli(paths, "remedies") == 2
    assert "not valid JSON" in capsys.readouterr().out
