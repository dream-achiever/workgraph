# SPDX-License-Identifier: Apache-2.0
"""LaunchAgent lifecycle E2E: install → start → stop stays stopped → start again.

Uses the real ``~/Library/LaunchAgents`` path (launchd cannot reliably execute
agents whose plist/config live under pytest's /var/folders temp tree).
"""

from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from helpers_discovery import make_git_repo
from workgraph.config import AppConfig, ConfigManager
from workgraph.daemon import (
    LAUNCH_AGENT_LABEL,
    DaemonState,
    install_launch_agent,
    install_update_checker_launch_agent,
    launch_agent_loaded,
    plist_path,
    probe_status,
    start_daemon,
    stop_daemon,
    uninstall_launch_agent,
)
from workgraph.instance import lock_path_for
from workgraph.ipc import ipc_path_for
from workgraph.platform import PosixPlatform, get_platform

pytestmark = [
    pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgent is macOS-only"),
    # The real LaunchAgent label is one per machine: under pytest-xdist keep
    # every test that loads it on one worker (see test_daemon_status.py).
    pytest.mark.xdist_group("launchd"),
    # run alone by scripts/check.sh, after the parallel run (test_daemon_status.py)
    pytest.mark.launchd,
]

_E2E_DATA_DIRNAME = "workgraph-lifecycle-e2e"


def _real_home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _launchctl_print() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", "print", f"gui/{os.getuid()}/{LAUNCH_AGENT_LABEL}"],
        capture_output=True,
        text=True,
        check=False,
    )


def _bootout() -> None:
    """Unload the job and wait until launchd says it is gone.

    ``launchctl bootout`` returns before the unload finishes under load. Not
    waiting made the next "not loaded" assertion flaky, and made the
    teardown's re-bootstrap of the developer's real daemon fail, leaving it
    unloaded after the suite.
    """
    subprocess.run(
        ["launchctl", "bootout", f"gui/{os.getuid()}/{LAUNCH_AGENT_LABEL}"],
        check=False,
        capture_output=True,
        text=True,
    )
    deadline = time.monotonic() + 15.0
    while launch_agent_loaded() and time.monotonic() < deadline:
        time.sleep(0.2)


def _wait_status(
    data_dir: Path,
    *,
    config_path: Path,
    home: Path,
    want_running: bool,
    timeout: float = 20.0,
) -> Any:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = probe_status(data_dir, config_path=config_path, home=home)
        if want_running:
            if last.state == DaemonState.RUNNING and last.responsive:
                return last
        elif last.state == DaemonState.NOT_RUNNING and not launch_agent_loaded():
            return last
        time.sleep(0.2)
    assert last is not None
    if want_running:
        raise AssertionError(
            f"timed out waiting for running daemon: state={last.state} "
            f"responsive={last.responsive} detail={last.detail} loaded={last.loaded}"
        )
    raise AssertionError(
        f"timed out waiting for stopped daemon: state={last.state} "
        f"loaded={launch_agent_loaded()} detail={last.detail}"
    )


@pytest.fixture
def isolated_agent(tmp_path: Path) -> Iterator[dict[str, Any]]:
    """Swap the real LaunchAgent for a test one; restore afterward."""
    home = _real_home()
    real_plist = plist_path(home)
    backup = home / "Library" / "LaunchAgents" / f".{LAUNCH_AGENT_LABEL}.plist.bak-e2e"
    had_real = real_plist.is_file()
    was_loaded = launch_agent_loaded()

    _bootout()
    if had_real:
        if backup.is_file():
            backup.unlink()
        real_plist.replace(backup)

    root = tmp_path / "src"
    make_git_repo(root / "app")

    support = home / "Library" / "Application Support" / _E2E_DATA_DIRNAME
    if support.exists():
        shutil.rmtree(support)
    support.mkdir(parents=True)
    data_dir = support.resolve()
    config_path = data_dir / "config.toml"
    config_path.write_text(
        "schema_version = 1\n"
        f'data_dir = "{data_dir}"\n'
        f'\n[discovery]\nroots = ["{root}"]\ndebounce_ms = 50\n'
        "rescan_seconds = 3600\n\n"
        '[[plugins]]\nname = "codegraph"\ncommand = ["codegraph"]\n'
        "enabled = false\n\n"
        '[[plugins]]\nname = "graphify"\ncommand = ["graphify"]\n'
        "enabled = false\n",
        encoding="utf-8",
    )
    config = ConfigManager().load_file(config_path)
    plat = get_platform()

    try:
        yield {
            "home": home,
            "plat": plat,
            "config": config,
            "config_path": config_path,
            "data_dir": data_dir,
            "root": root,
        }
    finally:
        _bootout()
        uninstall_launch_agent(home=home, unload=True)
        if support.exists():
            shutil.rmtree(support, ignore_errors=True)
        if backup.is_file():
            backup.replace(real_plist)
            if was_loaded:
                for _attempt in range(5):  # retry while launchd settles
                    subprocess.run(
                        [
                            "launchctl",
                            "bootstrap",
                            f"gui/{os.getuid()}",
                            str(real_plist),
                        ],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    if launch_agent_loaded():
                        break
                    time.sleep(1.0)


def test_install_does_not_start(isolated_agent: dict[str, Any]) -> None:
    home: Path = isolated_agent["home"]
    config: AppConfig = isolated_agent["config"]
    config_path: Path = isolated_agent["config_path"]
    data_dir: Path = isolated_agent["data_dir"]
    plat: PosixPlatform = isolated_agent["plat"]

    dest = install_launch_agent(
        config,
        config_path=config_path,
        platform=plat,
        home=home,
        load=False,
    )
    assert dest == plist_path(home)
    assert dest.is_file()
    time.sleep(0.5)
    assert not launch_agent_loaded()
    status = probe_status(data_dir, config_path=config_path, home=home)
    assert status.state == DaemonState.NOT_RUNNING
    assert status.installed is True
    assert status.loaded is False


def test_start_stop_start_idempotent_cycles(isolated_agent: dict[str, Any]) -> None:
    """Stop must bootout (KeepAlive must not relaunch); start restores running."""
    home: Path = isolated_agent["home"]
    config: AppConfig = isolated_agent["config"]
    config_path: Path = isolated_agent["config_path"]
    data_dir: Path = isolated_agent["data_dir"]
    plat: PosixPlatform = isolated_agent["plat"]

    install_launch_agent(
        config,
        config_path=config_path,
        platform=plat,
        home=home,
        load=False,
    )
    assert not launch_agent_loaded()

    for cycle in range(3):
        start_daemon(home=home)
        running = _wait_status(
            data_dir,
            config_path=config_path,
            home=home,
            want_running=True,
        )
        assert running.state == DaemonState.RUNNING, (
            f"cycle {cycle}: {running.detail}; "
            f"err_log={(home / 'Library' / 'Logs' / 'workgraph' / 'watch.err.log')}"
        )
        assert running.responsive is True
        assert running.pid is not None
        assert running.installed is True
        assert running.loaded is True
        assert lock_path_for(data_dir).is_file()
        assert ipc_path_for(data_dir).exists()

        printed = _launchctl_print()
        assert printed.returncode == 0, printed.stderr
        assert "state = running" in printed.stdout
        assert f"pid = {running.pid}" in printed.stdout

        stop_daemon(data_dir, home=home, settle_seconds=8.0)
        stopped = _wait_status(
            data_dir,
            config_path=config_path,
            home=home,
            want_running=False,
        )
        assert (
            stopped.state == DaemonState.NOT_RUNNING
        ), f"cycle {cycle}: {stopped.detail}"
        assert stopped.installed is True
        assert stopped.loaded is False
        assert stopped.pid is None
        assert not lock_path_for(data_dir).exists()

        time.sleep(1.5)
        assert not launch_agent_loaded()
        reprinted = _launchctl_print()
        assert reprinted.returncode != 0 or "state = running" not in reprinted.stdout
        after = probe_status(data_dir, config_path=config_path, home=home)
        assert after.state == DaemonState.NOT_RUNNING
        assert after.pid is None


def test_update_checker_launch_agent_installs_and_bootstraps() -> None:
    """ADR-0038: the update-checker LaunchAgent is a real, second, distinct
    plist that launchd can load alongside (not instead of) the watch
    daemon's own — ``StartInterval`` schedule, no ``KeepAlive``.

    Does not exercise the actual ``workgraph update`` self-update logic
    (unit-tested with mocked ``subprocess.run`` in ``test_daemon.py`` —
    running a real ``uv tool install --force`` against the live GitHub repo
    on every test run would be slow, network-dependent, and would mutate
    this machine's real ``workgraph`` install). ``/usr/bin/true`` stands in
    as the program so launchd has something harmless and real to load; this
    test only proves the plist itself installs/loads/unloads cleanly.
    """
    home = _real_home()
    label = "com.workgraph.update.e2e-test"
    dest = plist_path(home, label=label)
    assert not dest.is_file(), f"stale test plist from a previous run: {dest}"

    with patch(
        "workgraph.daemon.resolve_workgraph_executable",
        return_value=["/usr/bin/true"],
    ):
        try:
            written = install_update_checker_launch_agent(
                home=home, label=label, interval_seconds=3600, load=True
            )
            assert written == dest
            assert dest.is_file()
            text = dest.read_text(encoding="utf-8")
            assert "<key>StartInterval</key>" in text
            assert "<integer>3600</integer>" in text
            assert "<key>KeepAlive</key>" not in text
            assert "<string>/usr/bin/true</string>" in text

            time.sleep(0.5)
            printed = subprocess.run(
                ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
                capture_output=True,
                text=True,
                check=False,
            )
            assert printed.returncode == 0, printed.stderr
            assert label in printed.stdout
        finally:
            uninstall_launch_agent(home=home, unload=True, label=label)
            assert not dest.is_file()
