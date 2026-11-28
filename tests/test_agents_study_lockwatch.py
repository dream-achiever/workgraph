# SPDX-License-Identifier: Apache-2.0
"""Cards on the lock screen of a managed Mac: posted when the screen locks."""

from __future__ import annotations

import argparse
import plistlib
import subprocess
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli_lockwatch, lockscreen, lockwatch
from workgraph.agents.study import config as cfgmod


class FakeLaunchctl:
    def __init__(self, rc: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.rc = rc

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        rc = self.rc if argv[0] == "bootstrap" else 0
        return subprocess.CompletedProcess(argv, rc, "", "boom" if rc else "")


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path)
    hub.agents_dir.mkdir(parents=True)
    return hub


def test_plist_keeps_the_listener_running(paths: HubPaths) -> None:
    data = plistlib.loads(lockwatch.render_plist(paths, ["wg", "x"]))
    assert data["Label"] == lockwatch.LABEL
    assert data["ProgramArguments"] == ["wg", "x"]
    assert data["RunAtLoad"] is True and data["KeepAlive"] is True
    assert data["EnvironmentVariables"]["WORKGRAPH_HUB_HOME"] == str(paths.home)
    assert "StartCalendarInterval" not in data  # an event listener, no polling
    default = plistlib.loads(lockwatch.render_plist(paths))
    assert default["ProgramArguments"][-3:] == ["agents", "study", "lockwatch"]


def test_install_and_uninstall(paths: HubPaths) -> None:
    ctl = FakeLaunchctl()
    dest = lockwatch.install(paths, ctl)
    assert dest == lockwatch.plist_file(paths) and lockwatch.installed(paths)
    assert [c[0] for c in ctl.calls] == ["bootout", "bootstrap"]
    assert ctl.calls[1][-1] == str(dest)
    assert lockwatch.uninstall(paths, ctl) is True
    assert not lockwatch.installed(paths)
    assert lockwatch.uninstall(paths, ctl) is False
    with pytest.raises(RuntimeError, match="bootstrap failed: boom"):
        lockwatch.install(paths, FakeLaunchctl(rc=1))


def test_on_lock_runs_the_lockscreen_step(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(
        lockscreen, "step", lambda p, cfg, now, **k: seen.append(True) or "posted 9/9"
    )
    cli_lockwatch.on_lock(paths)
    assert seen == [True] and "posted 9/9" in capsys.readouterr().out
    monkeypatch.setattr(lockscreen, "step", lambda p, cfg, now, **k: "")
    cli_lockwatch.on_lock(paths)
    assert "nothing to post" in capsys.readouterr().out


def test_cli_install_uninstall_and_listen(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = cfgmod.StudyConfig()
    monkeypatch.setattr(lockwatch, "install", lambda p: Path("/x.plist"))
    monkeypatch.setattr(lockwatch, "uninstall", lambda p: True)
    monkeypatch.setattr(lockscreen, "enabled", lambda c: False)
    ns = argparse.Namespace(install=True, uninstall=False)
    assert cli_lockwatch._lockwatch(ns, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "installed" in out and "--lock-notify on" in out
    ns = argparse.Namespace(install=False, uninstall=True)
    assert cli_lockwatch._lockwatch(ns, paths, cfg) == 0
    assert "removed" in capsys.readouterr().out

    heard: list[object] = []
    monkeypatch.setattr(cli_lockwatch.sys, "platform", "darwin")
    monkeypatch.setattr(lockwatch, "listen", lambda cb: heard.append(cb))
    ns = argparse.Namespace(install=False, uninstall=False)
    assert cli_lockwatch._lockwatch(ns, paths, cfg) == 0
    assert len(heard) == 1
    monkeypatch.setattr(cli_lockwatch.sys, "platform", "linux")
    assert cli_lockwatch._lockwatch(ns, paths, cfg) == 1


def test_a_failing_lock_run_never_stops_the_listener(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """listen() wraps the callback; only the wrapper is tested here (no run loop)."""
    import ctypes

    calls: list[object] = []

    class CF:
        def __getattr__(self, name: str) -> object:
            fn = (
                (lambda *a: calls.append(a[2]))
                if name == "CFNotificationCenterAddObserver"
                else (lambda *a: None)
            )
            setattr(self, name, fn)
            return fn

    monkeypatch.setattr(ctypes.cdll, "LoadLibrary", lambda name: CF())

    def boom() -> None:
        raise ValueError("bad pack")

    lockwatch.listen(boom)
    calls[0](None, None, None, None, None)  # type: ignore[operator]
    assert "ValueError: bad pack" in capsys.readouterr().out
