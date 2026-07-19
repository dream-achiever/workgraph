# SPDX-License-Identifier: Apache-2.0
"""Daemon status must probe the LaunchAgent data_dir, not cwd .workgraph.toml."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from helpers_discovery import make_git_repo
from helpers_tools import requires_codegraph_and_graphify
from workgraph.config import ConfigManager, DiscoveryConfig
from workgraph.daemon import (
    DaemonState,
    default_daemon_config_path,
    install_launch_agent,
    load_daemon_cli_config,
    probe_status,
    provision_daemon_config,
    uninstall_launch_agent,
)
from workgraph.discovery import ManualGitStateWatch
from workgraph.framework import resolve_data_dir
from workgraph.instance import lock_path_for
from workgraph.ipc import ipc_path_for
from workgraph.platform import PosixPlatform, get_platform
from workgraph.watch import prepare_watch_app


def test_load_daemon_cli_config_ignores_cwd_workgraph_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: cwd .workgraph.toml must not divert daemon status data_dir."""
    home = tmp_path / "home"
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    daemon_cfg_path = default_daemon_config_path(plat)
    provision_daemon_config(None, platform=plat)

    other = tmp_path / "project"
    other.mkdir()
    (other / ".workgraph.toml").write_text(
        'schema_version = 1\ndata_dir = "/tmp/wrong-status-data-dir"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(other)

    config, loaded_path = load_daemon_cli_config(None, platform=plat)
    assert loaded_path == daemon_cfg_path.resolve()
    data_dir = resolve_data_dir(config, plat).expanduser().resolve()
    assert data_dir == plat.default_paths().data_dir.expanduser().resolve()
    assert "wrong-status-data-dir" not in str(data_dir)


def test_load_daemon_cli_config_explicit_override(tmp_path: Path) -> None:
    cfg = tmp_path / "custom.toml"
    cfg.write_text(
        f'schema_version = 1\ndata_dir = "{tmp_path / "custom-data"}"\n',
        encoding="utf-8",
    )
    config, loaded = load_daemon_cli_config(cfg)
    assert loaded == cfg.resolve()
    assert resolve_data_dir(config, get_platform()) == (tmp_path / "custom-data")


@requires_codegraph_and_graphify
def test_status_cli_finds_running_daemon_despite_cwd_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Start a watch under the daemon data_dir; status from another cwd must see it.

    ``provision_daemon_config`` enables codegraph+graphify; prepare_watch_app
    therefore requires those binaries on PATH (same guard as other plugin e2e).
    """
    home = tmp_path / "home"
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    monkeypatch.setenv("HOME", str(home))

    root = tmp_path / "src"
    make_git_repo(root / "app")
    _config, config_path = provision_daemon_config(None, platform=plat)
    watch_config = replace(
        _config,
        discovery=DiscoveryConfig(roots=(root,), debounce_ms=0, rescan_seconds=3600),
    )
    data_dir = resolve_data_dir(watch_config, plat).expanduser().resolve()

    app = prepare_watch_app(
        config=watch_config,
        database_path=data_dir / "db.sqlite3",
        platform=plat,
        git_watch=ManualGitStateWatch(),
        configure_logs=False,
    )
    thread = threading.Thread(
        target=lambda: app.run(install_signals=False),
        daemon=True,
    )
    thread.start()
    try:
        status = None
        for _ in range(80):
            status = probe_status(data_dir, config_path=config_path)
            if status.state == DaemonState.RUNNING and status.responsive:
                break
            time.sleep(0.05)
        assert status is not None
        assert status.state == DaemonState.RUNNING
        assert status.responsive is True
        assert status.pid == os.getpid()
        assert lock_path_for(data_dir).is_file()
        assert ipc_path_for(data_dir).exists()

        other = tmp_path / "other-cwd"
        other.mkdir()
        (other / ".workgraph.toml").write_text(
            f'schema_version = 1\ndata_dir = "{tmp_path / "wrong"}"\n',
            encoding="utf-8",
        )
        env = {**os.environ, "HOME": str(home)}
        result = subprocess.run(
            [sys.executable, "-m", "workgraph", "daemon", "status"],
            cwd=other,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "state=running" in result.stdout
        assert "responsive=True" in result.stdout
        assert f"pid={os.getpid()}" in result.stdout
        assert str(data_dir) in result.stdout
        data_line = next(
            line for line in result.stdout.splitlines() if line.startswith("data_dir=")
        )
        assert "wrong" not in data_line
    finally:
        app.request_stop()
        thread.join(timeout=10)


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgent is macOS-only")
def test_daemon_install_start_status_matches_launchctl(tmp_path: Path) -> None:
    """install → start → status running/responsive; PID matches launchctl."""
    import pwd
    import shutil

    from workgraph.daemon import start_daemon

    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    real_plist = real_home / "Library" / "LaunchAgents" / "com.workgraph.watch.plist"
    backup = (
        real_home
        / "Library"
        / "LaunchAgents"
        / ".com.workgraph.watch.plist.bak-status-e2e"
    )
    had_real = real_plist.is_file()
    was_loaded = (
        subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/com.workgraph.watch"],
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        == 0
    )
    subprocess.run(
        ["launchctl", "bootout", f"gui/{os.getuid()}/com.workgraph.watch"],
        check=False,
        capture_output=True,
        text=True,
    )
    if had_real:
        if backup.is_file():
            backup.unlink()
        real_plist.replace(backup)

    root = tmp_path / "src"
    make_git_repo(root / "app")
    support = (
        real_home / "Library" / "Application Support" / "workgraph-status-e2e"
    ).resolve()
    if support.exists():
        shutil.rmtree(support)
    support.mkdir(parents=True)
    config_path = support / "config.toml"
    config_path.write_text(
        "schema_version = 1\n"
        f'data_dir = "{support}"\n'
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
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()

    try:
        install_launch_agent(
            config,
            config_path=config_path,
            platform=plat,
            home=real_home,
            load=False,
        )
        start_daemon(home=real_home)
        status = None
        for _ in range(100):
            status = probe_status(support, config_path=config_path, home=real_home)
            if status.state == DaemonState.RUNNING and status.responsive:
                break
            time.sleep(0.1)
        assert status is not None
        assert status.state == DaemonState.RUNNING, status.detail
        assert status.responsive is True
        assert status.pid is not None
        assert status.installed is True
        assert status.loaded is True

        cli = subprocess.run(
            [
                sys.executable,
                "-m",
                "workgraph",
                "daemon",
                "status",
                "--config",
                str(config_path),
            ],
            cwd=unrelated,
            capture_output=True,
            text=True,
            check=False,
        )
        assert cli.returncode == 0, cli.stdout + cli.stderr
        assert "state=running" in cli.stdout
        assert "installed=True" in cli.stdout
        assert "loaded=True" in cli.stdout
        assert "responsive=True" in cli.stdout
        assert f"pid={status.pid}" in cli.stdout

        printed = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/com.workgraph.watch"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert printed.returncode == 0, printed.stderr
        assert f"pid = {status.pid}" in printed.stdout
    finally:
        uninstall_launch_agent(home=real_home, unload=True)
        if support.exists():
            shutil.rmtree(support, ignore_errors=True)
        if backup.is_file():
            backup.replace(real_plist)
            if was_loaded:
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
