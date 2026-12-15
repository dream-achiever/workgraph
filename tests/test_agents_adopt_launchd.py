# SPDX-License-Identifier: Apache-2.0
"""``agents adopt --launchd``: LaunchAgents become schedule jobs (ADR-0076)."""

from __future__ import annotations

import argparse
import plistlib
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import adopt_launchd as al
from workgraph.agents import doctor
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import model, runner


def _hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    al.agents_dir(paths).mkdir(parents=True)
    return paths


def _plist(paths: HubPaths, label: str, **keys: Any) -> Path:
    data = {"Label": label, "ProgramArguments": ["/bin/echo", "hi"], **keys}
    p = al.agents_dir(paths) / f"{label}.plist"
    p.write_bytes(plistlib.dumps(data))
    return p


def _agent(paths: HubPaths, label: str, **keys: Any) -> al.Agent:
    p = _plist(paths, label, **keys)
    return al.classify(paths, p, plistlib.loads(p.read_bytes()))


def _j(a: al.Agent) -> model.Job:
    assert a.job is not None
    return a.job


class FakeCtl:
    def __init__(self, rc: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.rc = rc

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.rc, "", "boom" if self.rc else "")


def test_weekday_calendar_becomes_days_and_time(tmp_path):
    paths = _hub(tmp_path)
    cal = [{"Weekday": w, "Hour": 8, "Minute": 30} for w in (1, 2, 3, 4, 5)]
    a = _agent(paths, "com.me.brief", StartCalendarInterval=cal)
    assert a.state == "adoptable"
    assert _j(a).at == ["08:30"] and _j(a).days == ["mon", "tue", "wed", "thu", "fri"]
    assert _j(a).name == "me.brief" and _j(a).origin == "launchd:com.me.brief"


@pytest.mark.parametrize("weekday", [0, 7])
def test_launchd_sunday_is_0_or_7(tmp_path, weekday):
    paths = _hub(tmp_path)
    a = _agent(
        paths, "com.me.x", StartCalendarInterval={"Weekday": weekday, "Hour": 10}
    )
    assert _j(a).days == ["sun"] and _j(a).at == ["10:00"]


def test_every_day_times_have_no_days(tmp_path):
    paths = _hub(tmp_path)
    cal = [{"Hour": 2, "Minute": 0}, {"Hour": 13, "Minute": 0}]
    a = _agent(paths, "com.me.index", StartCalendarInterval=cal)
    assert _j(a).at == ["02:00", "13:00"] and _j(a).days == []


def test_hourly_calendar_becomes_interval(tmp_path):
    paths = _hub(tmp_path)
    a = _agent(paths, "com.me.h", StartCalendarInterval={"Minute": 17})
    assert _j(a).every_minutes == 60 and any("minute offset" in n for n in a.notes)


@pytest.mark.parametrize(
    "cal, reason",
    [
        ({"Day": 1, "Hour": 9}, "Day"),
        ([{"Minute": 5}, {"Hour": 9}], "mixes hourly"),
        ([{"Weekday": 1, "Hour": 9}, {"Weekday": 2, "Hour": 10}], "different times"),
    ],
)
def test_unfaithful_calendars_are_blocked(tmp_path, cal, reason):
    paths = _hub(tmp_path)
    a = _agent(paths, "com.me.c", StartCalendarInterval=cal)
    assert a.state == "blocked" and reason in a.blockers[0]


def test_short_interval_is_raised_to_dispatcher_tick(tmp_path):
    paths = _hub(tmp_path)
    a = _agent(paths, "com.me.i", StartInterval=120)
    assert _j(a).every_minutes == 5 and any("every 5 min" in n for n in a.notes)
    assert _j(_agent(paths, "com.me.j", StartInterval=900)).every_minutes == 15


def test_network_watch_is_network_change_and_file_watch_is_watch(tmp_path):
    paths = _hub(tmp_path)
    a = _agent(
        paths, "com.me.vpn", StartInterval=900, WatchPaths=["/var/run/resolv.conf"]
    )
    assert a.state == "adoptable" and _j(a).on == ["network-change"]
    assert _j(a).watch == []
    b = _agent(paths, "com.me.files", StartInterval=120, WatchPaths=["/tmp/x"])
    assert b.state == "adoptable" and _j(b).watch == ["/tmp/x"]
    assert any("checked at each 5-min tick" in n for n in b.notes)
    c = _agent(paths, "com.me.q", StartInterval=120, QueueDirectories=["/tmp/q"])
    assert c.state == "blocked" and "QueueDirectories" in c.blockers[0]


def test_unknown_key_blocks_and_tuning_keys_are_notes(tmp_path):
    paths = _hub(tmp_path)
    a = _agent(paths, "com.me.q", StartInterval=600, QueueDirectories=["/tmp"])
    assert a.state == "blocked" and "QueueDirectories" in a.blockers[0]
    b = _agent(
        paths,
        "com.me.n",
        StartInterval=600,
        StandardOutPath="/l",
        StandardErrorPath="/l",
    )
    assert b.state == "adoptable" and len(b.notes) == 1


def test_env_and_working_directory(tmp_path):
    paths = _hub(tmp_path)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(paths.home), "TOKEN_FILE": "~/t"}
    a = _agent(
        paths,
        "com.me.e",
        StartInterval=600,
        EnvironmentVariables=env,
        WorkingDirectory="/srv/repo",
        RunAtLoad=True,
    )
    step = _j(a).steps[0]
    assert step.argv == ["/usr/bin/env", "TOKEN_FILE=~/t", "/bin/echo", "hi"]
    assert step.cwd == "/srv/repo" and _j(a).on == ["login"]
    odd = _agent(
        paths, "com.me.p", StartInterval=600, EnvironmentVariables={"PATH": "/x"}
    )
    assert _j(odd).steps[0].argv[:2] == ["/usr/bin/env", "PATH=/x"]


@pytest.mark.parametrize(
    "label, keys, state",
    [
        ("com.workgraph.update", {"StartInterval": 600}, "workgraph"),
        ("com.vendor.agent", {"MachServices": {"x": True}, "StartInterval": 60}, "app"),
        (
            "com.vendor.ui",
            {
                "ProgramArguments": ["/Applications/V.app/Contents/MacOS/V"],
                "StartInterval": 60,
            },
            "app",
        ),
        ("com.me.serve", {"KeepAlive": True, "RunAtLoad": True}, "service"),
        ("com.me.boot", {"RunAtLoad": True}, "service"),
    ],
)
def test_not_ours_to_adopt(tmp_path, label, keys, state):
    paths = _hub(tmp_path)
    assert _agent(paths, label, **keys).state == state


def test_apply_then_undo_round_trip(tmp_path):
    paths = _hub(tmp_path)
    plist = _plist(paths, "com.me.r", StartCalendarInterval={"Hour": 18, "Minute": 0})
    original = plist.read_bytes()
    a = al.plan(paths, "com.me.r")
    assert any("dispatcher is not installed" in n for n in a.notes)
    ctl = FakeCtl()
    kept = al.apply(paths, a, launchctl=ctl)
    assert not plist.exists() and kept.read_bytes() == original
    assert ctl.calls[0][0] == "bootout" and ctl.calls[0][1].endswith("/com.me.r")
    job = model.load_jobs(paths)["me.r"]
    assert job.at == ["18:00"] and job.origin == "launchd:com.me.r"
    assert [r.state for r in al.scan(paths)] == ["adopted"]

    restored = al.undo(paths, "com.me.r", launchctl=ctl)
    assert restored.read_bytes() == original and not kept.exists()
    assert ctl.calls[1][0] == "bootstrap"
    assert "me.r" not in model.load_jobs(paths)


def test_plan_refuses_name_clash_and_blocked(tmp_path):
    paths = _hub(tmp_path)
    _plist(paths, "com.me.a", StartInterval=600)
    model.save_jobs(
        paths, {"me.a": model.Job("me.a", [model.Step(["true"])], every_minutes=5)}
    )
    with pytest.raises(ValueError, match="exists"):
        al.plan(paths, "com.me.a")
    assert _j(al.plan(paths, "com.me.a", name="other")).name == "other"
    _plist(paths, "com.me.b", StartInterval=60, QueueDirectories=["/tmp/f"])
    with pytest.raises(ValueError, match="cannot be adopted"):
        al.plan(paths, "com.me.b")


def test_plan_marks_model_job_and_preconditions(tmp_path):
    paths = _hub(tmp_path)
    _plist(paths, "com.me.m", StartCalendarInterval={"Hour": 9, "Minute": 15})
    plain = _j(al.plan(paths, "com.me.m"))
    assert plain.models is False and plain.requires == []  # default: as before
    job = _j(al.plan(paths, "com.me.m", models=True, requires=["network", "network"]))
    assert job.models is True and job.requires == ["network"]
    with pytest.raises(ValueError, match="precondition"):
        al.plan(paths, "com.me.m", requires=["moon-phase"])


def test_cli_models_flag_reaches_saved_job(tmp_path, capsys):
    paths = _hub(tmp_path)
    _plist(paths, "com.me.c", StartCalendarInterval={"Hour": 9, "Minute": 15})
    args = argparse.Namespace(
        name="com.me.c",
        undo=False,
        yes=False,
        json=True,
        launchd=True,
        as_name="",
        models=True,
        requires=["ac-power"],
    )
    assert al.cmd(args, paths) == 0
    out = capsys.readouterr().out
    assert '"models": true' in out and '"ac-power"' in out
    assert model.load_jobs(paths) == {}  # dry run writes nothing


def test_undo_reports_failed_bootstrap(tmp_path):
    paths = _hub(tmp_path)
    _plist(paths, "com.me.u", StartInterval=600)
    al.apply(paths, al.plan(paths, "com.me.u"), launchctl=FakeCtl())
    with pytest.raises(RuntimeError, match="bootstrap failed"):
        al.undo(paths, "com.me.u", launchctl=FakeCtl(rc=5))
    assert (al.agents_dir(paths) / "com.me.u.plist").is_file()


def test_step_cwd_round_trips_and_runs(tmp_path):
    s = model.Step(["pwd"], 10, str(tmp_path))
    assert model.Step.parse(s.to_json()).cwd == str(tmp_path)
    assert "cwd" not in model.Step(["pwd"]).to_json()
    res = runner.run_step(["/bin/pwd"], 10, tmp_path / "log", cwd=str(tmp_path))
    assert res.exit == 0 and str(tmp_path.resolve()) in res.tail


def test_cli_dry_run_writes_nothing(tmp_path, capsys):
    paths = _hub(tmp_path)
    plist = _plist(paths, "com.me.d", StartInterval=600)
    args = argparse.Namespace(
        name="com.me.d", undo=False, yes=False, json=False, launchd=True, as_name=""
    )
    assert al.cmd(args, paths) == 0
    assert "dry run" in capsys.readouterr().out
    assert plist.is_file() and model.load_jobs(paths) == {}


def test_doctor_lists_adoptable_and_blocked(tmp_path):
    paths = _hub(tmp_path)
    _plist(paths, "com.me.ok", StartInterval=600)
    _plist(paths, "com.me.no", StartInterval=60, QueueDirectories=["/tmp/f"])
    msgs = [f.message for f in doctor.check_personal_launchagents(paths)]
    assert any("com.me.ok runs outside" in m for m in msgs)
    assert any("com.me.no cannot move" in m for m in msgs)
