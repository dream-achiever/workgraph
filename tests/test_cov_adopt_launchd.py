# SPDX-License-Identifier: Apache-2.0
"""Coverage for ``workgraph.agents.adopt_launchd``: edge cases of conversion,
scanning, apply/undo refusals and the CLI. ``launchctl`` is always faked."""

from __future__ import annotations

import argparse
import json
import plistlib
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import adopt_launchd as al
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import launchd, model


def _hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    al.agents_dir(paths).mkdir(parents=True)
    return paths


def _plist(paths: HubPaths, label: str, **keys: Any) -> Path:
    data = {"Label": label, "ProgramArguments": ["/bin/echo", "hi"], **keys}
    p = al.agents_dir(paths) / f"{label}.plist"
    p.write_bytes(plistlib.dumps(data))
    return p


def _classify(paths: HubPaths, data: dict[str, Any]) -> al.Agent:
    p = al.agents_dir(paths) / f"{data.get('Label', 'x')}.plist"
    p.write_bytes(plistlib.dumps(data))
    return al.classify(paths, p, data)


class FakeCtl:
    def __init__(self, rc: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.rc = rc

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.rc, "", "")


def _args(**kw: Any) -> argparse.Namespace:
    base = {
        "name": None,
        "undo": False,
        "yes": False,
        "json": False,
        "launchd": True,
        "as_name": "",
    }
    return argparse.Namespace(**{**base, **kw})


def test_launchctl_wrapper_runs_launchctl(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        seen["argv"], seen["kw"] = argv, kw
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(al.subprocess, "run", fake_run)
    assert al._launchctl(["list"]).returncode == 0
    assert seen["argv"] == ["launchctl", "list"]
    assert seen["kw"]["timeout"] == 30 and seen["kw"]["check"] is False


def test_job_name_without_reverse_dns_prefix() -> None:
    assert al.job_name("My Tool.Sync") == "my-tool.sync"
    assert al.job_name("com.---") == "launchagent"


def test_program_key_and_missing_program(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    a = _classify(
        paths, {"Label": "com.me.p", "Program": "/bin/date", "StartInterval": 600}
    )
    assert a.state == "adoptable"
    assert a.job is not None and a.job.steps[0].argv == ["/bin/date"]
    b = _classify(paths, {"Label": "com.me.n", "StartInterval": 600})
    assert b.state == "blocked"
    assert "no ProgramArguments" in b.blockers


def test_disabled_and_run_at_load(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    a = _classify(
        paths,
        {
            "Label": "com.me.d",
            "ProgramArguments": ["/bin/true"],
            "StartInterval": 900,
            "Disabled": True,
            "RunAtLoad": True,
        },
    )
    assert a.state == "adoptable"
    assert a.job is not None
    assert a.job.enabled is False and a.job.on == ["login"]
    assert a.job.every_minutes == 15
    assert any("Disabled" in n for n in a.notes)


def test_invalid_job_becomes_blocker(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    a = _classify(
        paths,
        {
            "Label": "com.me.bad",
            "ProgramArguments": ["/bin/true"],
            "StartCalendarInterval": {"Hour": 25, "Minute": 0},
        },
    )
    assert a.state == "blocked"
    assert any("not HH:MM" in b for b in a.blockers)


def test_agent_to_json_with_and_without_job(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    a = _classify(
        paths, {"Label": "com.me.j", "ProgramArguments": ["/x"], "StartInterval": 600}
    )
    data = a.to_json()
    assert data["state"] == "adoptable" and data["job"]["name"] == "me.j"
    assert al.Agent("l", Path("/p"), "service").to_json()["job"] is None


def test_scan_reports_unreadable_and_non_dict(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    (al.agents_dir(paths) / "broken.plist").write_text("not a plist")
    (al.agents_dir(paths) / "list.plist").write_bytes(plistlib.dumps([1, 2]))
    rows = {a.label: a for a in al.scan(paths)}
    assert rows["broken"].state == "blocked"
    assert rows["broken"].blockers[0].startswith("unreadable:")
    assert rows["list"].state == "blocked"
    assert "not a plist dictionary" in rows["list"].blockers[0]
    with pytest.raises(ValueError, match="no LaunchAgent 'nope'"):
        al.find(paths, "nope")


def test_plan_refuses_service_without_blockers(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    _plist(paths, "com.me.svc", KeepAlive=True)
    with pytest.raises(ValueError, match="it is service"):
        al.plan(paths, "com.me.svc")


def test_plan_with_dispatcher_installed_has_no_note(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    launchd.plist_file(paths).write_bytes(plistlib.dumps({"Label": launchd.LABEL}))
    _plist(paths, "com.me.ok", StartInterval=600)
    a = al.plan(paths, "com.me.ok")
    assert not any("dispatcher" in n for n in a.notes)


def test_apply_refuses_when_kept_exists(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    _plist(paths, "com.me.k", StartInterval=600)
    a = al.plan(paths, "com.me.k")
    kept = al.kept_dir(paths) / "com.me.k.plist"
    kept.parent.mkdir(parents=True)
    kept.write_text("old")
    ctl = FakeCtl()
    with pytest.raises(ValueError, match="earlier adoption"):
        al.apply(paths, a, launchctl=ctl)
    assert ctl.calls == [] and model.load_jobs(paths) == {}


def test_undo_refusals(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    with pytest.raises(ValueError, match="no adopted LaunchAgent"):
        al.undo(paths, "com.me.x", launchctl=FakeCtl())
    _plist(paths, "com.me.x", StartInterval=600)
    al.apply(paths, al.plan(paths, "com.me.x"), launchctl=FakeCtl())
    _plist(paths, "com.me.x", StartInterval=600)  # a new one appeared since
    ctl = FakeCtl()
    with pytest.raises(ValueError, match="not overwriting"):
        al.undo(paths, "com.me.x", launchctl=ctl)
    assert ctl.calls == []
    assert "me.x" in model.load_jobs(paths)


def test_describe_every_part() -> None:
    job = model.Job(
        "j",
        [model.Step(["true"])],
        at=["08:00", "09:00"],
        days=["mon"],
        every_minutes=10,
        on=["login"],
    )
    assert al._describe(job) == "at 08:00,09:00; on mon; every 10 min; on login"


def test_print_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths = _hub(tmp_path)
    _plist(paths, "com.me.ok", StartInterval=600)
    _plist(paths, "com.me.blk", StartInterval=600, QueueDirectories=["/tmp/f"])
    _plist(paths, "com.me.w", StartInterval=600, WatchPaths=["/tmp/f"])
    _plist(paths, "com.workgraph.x", StartInterval=600)
    al.print_table(al.scan(paths))
    lines = capsys.readouterr().out.splitlines()
    by_label = {line.split()[0]: line for line in lines}
    assert "-> schedule job me.ok (every 10 min)" in by_label["com.me.ok"]
    assert "QueueDirectories" in by_label["com.me.blk"]
    assert "adoptable" in by_label["com.me.w"]  # file watch: the watch trigger
    assert by_label["com.workgraph.x"].split()[1] == "workgraph"


def test_cmd_lists_table_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _hub(tmp_path)
    _plist(paths, "com.me.ok", StartInterval=600)
    assert al.cmd(_args(), paths) == 0
    assert "com.me.ok" in capsys.readouterr().out
    assert al.cmd(_args(json=True), paths) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["label"] == "com.me.ok" and rows[0]["state"] == "adoptable"


def test_cmd_errors_return_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _hub(tmp_path)
    assert al.cmd(_args(name="missing"), paths) == 2
    assert "adopt: no LaunchAgent" in capsys.readouterr().out
    assert al.cmd(_args(name="missing", undo=True), paths) == 2


def test_cmd_json_dry_run_then_yes_then_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _hub(tmp_path)
    ctl = FakeCtl()
    monkeypatch.setattr(al, "_launchctl", ctl)
    plist = _plist(paths, "com.me.y", StartInterval=60, StandardOutPath="/tmp/o")

    assert al.cmd(_args(name="com.me.y", json=True), paths) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["job"]["name"] == "me.y" and plist.is_file()

    assert al.cmd(_args(name="com.me.y", yes=True, as_name="mine"), paths) == 0
    out = capsys.readouterr().out
    assert "note: StandardOutPath" in out and "note: ran every 60s" in out
    assert "adopted com.me.y: plist kept at" in out
    assert not plist.exists()
    assert "mine" in model.load_jobs(paths)
    assert ctl.calls[0][0] == "bootout"

    assert al.cmd(_args(name="com.me.y", undo=True), paths) == 0
    assert "restored and loaded" in capsys.readouterr().out
    assert plist.is_file() and "mine" not in model.load_jobs(paths)
    assert ctl.calls[1][0] == "bootstrap"
