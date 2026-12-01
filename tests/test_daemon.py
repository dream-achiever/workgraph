# SPDX-License-Identifier: Apache-2.0
"""Daemon status, plist render, and CLI lifecycle helpers."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from helpers_discovery import make_git_repo
from workgraph.__main__ import main
from workgraph.config import AppConfig, ConfigManager, DiscoveryConfig
from workgraph.daemon import (
    LAUNCH_AGENT_LABEL,
    DaemonState,
    _settle_loaded,
    default_daemon_config_text,
    ensure_daemon_config,
    install_launch_agent,
    probe_status,
    provision_daemon_config,
    remove_daemon_state_dirs,
    render_plist,
    resolve_workgraph_executable,
    start_daemon,
    stop_daemon,
    uninstall_daemon,
    uninstall_launch_agent,
    watch_program_argv,
)
from workgraph.db import Database, Migrator
from workgraph.discovery import ManualGitStateWatch
from workgraph.instance import InstanceConflictError, InstanceLock, lock_path_for
from workgraph.ipc import ipc_path_for
from workgraph.platform import PosixPlatform
from workgraph.plugins.resolve import resolve_tool_binary
from workgraph.watch import prepare_watch_app


def test_render_plist_contains_keepalive_and_args() -> None:
    text = render_plist(
        program_argv=["/usr/local/bin/workgraph", "watch", "--config", "/c.toml"],
        stdout_path=Path("/tmp/out"),
        stderr_path=Path("/tmp/err"),
        workdir=Path("/home/u"),
    )
    assert LAUNCH_AGENT_LABEL in text
    assert "<key>KeepAlive</key>" in text
    assert "<true/>" in text
    assert "<string>/usr/local/bin/workgraph</string>" in text
    assert "<string>--config</string>" in text


def test_probe_not_running(tmp_path: Path) -> None:
    status = probe_status(tmp_path)
    assert status.state == DaemonState.NOT_RUNNING
    assert status.responsive is False


def test_probe_stale_pidfile(tmp_path: Path) -> None:
    lock_path_for(tmp_path).write_text("999999999\n", encoding="utf-8")
    status = probe_status(tmp_path)
    assert status.state == DaemonState.STALE
    assert status.pid == 999999999


def test_probe_running_responsive(tmp_path: Path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(roots=(root,), rescan_seconds=60),
    )
    app = prepare_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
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
        for _ in range(50):
            status = probe_status(tmp_path / "data")
            if status.state == DaemonState.RUNNING and status.responsive:
                break
            time.sleep(0.05)
        assert status is not None
        assert status.state == DaemonState.RUNNING
        assert status.responsive is True
        assert status.pid == os.getpid()
    finally:
        app.request_stop()
        thread.join(timeout=5)


def test_second_prepare_watch_app_fails(tmp_path: Path) -> None:
    """Second watch against the same data dir fails before racing the first."""
    root = tmp_path / "src"
    make_git_repo(root / "app")
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(roots=(root,), debounce_ms=0, rescan_seconds=60),
    )
    first = prepare_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
        git_watch=ManualGitStateWatch(),
        configure_logs=False,
    )
    thread = threading.Thread(
        target=lambda: first.run(install_signals=False),
        daemon=True,
    )
    thread.start()
    try:
        for _ in range(50):
            if (
                lock_path_for(tmp_path / "data").is_file()
                and ipc_path_for(tmp_path / "data").exists()
            ):
                break
            time.sleep(0.05)
        with pytest.raises(InstanceConflictError) as excinfo:
            prepare_watch_app(
                config=config,
                database_path=tmp_path / "data" / "db2.sqlite3",
                git_watch=ManualGitStateWatch(),
                configure_logs=False,
            )
        assert excinfo.value.pid == os.getpid()
    finally:
        first.request_stop()
        thread.join(timeout=5)


def test_shutdown_removes_lock_and_socket(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data")
    app = prepare_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
        git_watch=ManualGitStateWatch(),
        configure_logs=False,
    )
    app._acquire_runtime()
    data = tmp_path / "data"
    assert lock_path_for(data).is_file()
    assert ipc_path_for(data).exists()
    app.shutdown(wait_workers=False)
    assert not lock_path_for(data).exists()
    assert not ipc_path_for(data).exists()


def test_start_requires_install(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "workgraph.daemon.plist_path",
        lambda home=None, **_: tmp_path / "x.plist",
    )
    with pytest.raises(RuntimeError, match="LaunchAgent not installed"):
        start_daemon(home=tmp_path)


def test_install_writes_plist_without_launchctl(
    tmp_path: Path, monkeypatch: Any
) -> None:
    home = tmp_path / "home"
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    monkeypatch.setattr("workgraph.daemon.get_platform", lambda: plat)
    monkeypatch.setattr(
        "workgraph.daemon._launchctl_bootstrap",
        MagicMock(side_effect=AssertionError("should not load")),
    )
    config_path = tmp_path / "c.toml"
    ensure_daemon_config(config_path)
    config = ConfigManager().load_file(config_path)
    dest = install_launch_agent(
        config,
        config_path=config_path,
        platform=plat,
        home=home,
        load=False,
    )
    assert dest.is_file()
    text = dest.read_text(encoding="utf-8")
    assert "KeepAlive" in text
    assert "watch" in text
    assert "--config" in text
    assert str(config_path.resolve()) in text


def test_probe_status_clean_when_uninstalled(tmp_path: Path, monkeypatch: Any) -> None:
    home = tmp_path / "home"
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    data = plat.default_paths().data_dir
    monkeypatch.setattr("workgraph.daemon.get_platform", lambda: plat)
    monkeypatch.setattr("workgraph.daemon.launch_agent_loaded", lambda **_: False)
    status = probe_status(data, home=home)
    assert status.state == DaemonState.NOT_RUNNING
    assert status.installed is False
    assert status.data_dir_exists is False
    assert "clean" in status.detail


def test_uninstall_removes_plist(tmp_path: Path, monkeypatch: Any) -> None:
    home = tmp_path / "home"
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    dest = agents / f"{LAUNCH_AGENT_LABEL}.plist"
    dest.write_text("<plist/>", encoding="utf-8")
    monkeypatch.setattr(
        "workgraph.daemon.get_platform",
        lambda: PosixPlatform("darwin", env={"HOME": str(home)}),
    )
    bootout = MagicMock()
    monkeypatch.setattr("workgraph.daemon._launchctl_bootout", bootout)
    uninstall_launch_agent(home=home, unload=True)
    assert not dest.exists()
    bootout.assert_called_once()


def test_uninstall_daemon_removes_plist_and_state(
    tmp_path: Path, monkeypatch: Any
) -> None:
    home = tmp_path / "home"
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    paths = plat.default_paths()
    for d in (paths.data_dir, paths.log_dir, paths.runtime_dir):
        d.mkdir(parents=True, exist_ok=True)
    (paths.data_dir / "config.toml").write_text(
        "schema_version = 1\n", encoding="utf-8"
    )
    (paths.data_dir / "workgraph.sqlite3").write_bytes(b"x")
    (paths.log_dir / "watch.err.log").write_text("err\n", encoding="utf-8")

    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    dest = agents / f"{LAUNCH_AGENT_LABEL}.plist"
    dest.write_text("<plist/>", encoding="utf-8")

    monkeypatch.setattr("workgraph.daemon.get_platform", lambda: plat)
    bootout = MagicMock()
    monkeypatch.setattr("workgraph.daemon._launchctl_bootout", bootout)

    removed_pair = uninstall_daemon(home=home, unload=True, platform=plat)
    had_plist, removed = removed_pair
    assert had_plist is True
    assert not dest.exists()
    bootout.assert_called_once()
    assert not paths.data_dir.exists()
    assert not paths.log_dir.exists()
    assert not paths.runtime_dir.exists()
    assert paths.data_dir.resolve() in removed
    assert paths.log_dir.resolve() in removed


def test_cli_uninstall_refuses_then_confirms_against_real_repo_groups_row(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """R25 real-behavior proof (Investigation 027): a real `repo_groups` row,
    built through the actual `Database`/`Migrator` classes (not a mock), must
    survive `workgraph daemon uninstall` without `--confirm`, and must
    actually be deleted with `--confirm` — driven through the real CLI
    entrypoint (`main`), not directly against `uninstall_daemon`. The mocked
    tests in `test_watch_cli.py` only prove the guard is wired; this proves
    it holds against a real on-disk DB, the shape of the 2026-07-29
    incident."""
    home = tmp_path / "home"
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    paths = plat.default_paths()
    data_dir = paths.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)

    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f'schema_version = 1\ndata_dir = "{data_dir}"\n',
        encoding="utf-8",
    )

    db_path = data_dir / "workgraph.sqlite3"
    db = Database(db_path)
    Migrator(db).migrate()
    db.execute(
        "INSERT INTO repo_groups (id, name, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)",
        ("g1", "Campaign Project", "2026-07-26T00:00:00", "2026-07-26T00:00:00"),
    )
    db.close()

    # Same isolation pattern as test_uninstall_daemon_removes_plist_and_state:
    # a fake darwin platform (host-independent, R23's lesson) injected at
    # both import sites `_cmd_daemon_uninstall` actually calls `get_platform`
    # from, plus an isolated LaunchAgent label and a mocked launchctl.
    monkeypatch.setenv("WORKGRAPH_LAUNCH_AGENT_LABEL", "com.workgraph.watch.test-r25")
    monkeypatch.setattr("workgraph.__main__.get_platform", lambda: plat)
    monkeypatch.setattr("workgraph.daemon.get_platform", lambda: plat)
    monkeypatch.setattr("workgraph.daemon._launchctl_bootout", MagicMock())

    rc_refused = main(["daemon", "uninstall", "--config", str(cfg)])
    err = capsys.readouterr().err
    assert rc_refused == 1
    assert "repo_groups=1" in err
    assert data_dir.exists()
    assert db_path.exists()
    check = Database(db_path)
    row = check.fetchall("SELECT COUNT(*) AS c FROM repo_groups")[0]
    assert row["c"] == 1
    check.close()

    rc_confirmed = main(["daemon", "uninstall", "--config", str(cfg), "--confirm"])
    out = capsys.readouterr().out
    assert rc_confirmed == 0
    assert not data_dir.exists()
    # Plan E6: the confirmed delete first saved a consistent copy beside it.
    backups = list(data_dir.parent.glob(f"{data_dir.name}-uninstall-backup-*"))
    assert len(backups) == 1
    saved = backups[0] / "workgraph.sqlite3"
    assert f"backed up the database to {saved}" in out
    assert oct(saved.stat().st_mode & 0o777) == "0o600"
    restored = Database(saved)
    assert restored.fetchall("SELECT name FROM repo_groups")[0]["name"] == (
        "Campaign Project"
    )
    restored.close()


def test_backup_database_without_a_database_is_a_no_op(tmp_path: Path) -> None:
    from workgraph.__main__ import backup_database

    (tmp_path / "data").mkdir()
    assert backup_database(tmp_path / "data") is None
    assert list(tmp_path.iterdir()) == [tmp_path / "data"]


def test_remove_daemon_state_dirs_refuses_unsafe_path(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    # Bare home must not be deleted even if passed as data_dir.
    removed = remove_daemon_state_dirs(data_dir=home, platform=plat)
    assert home.exists()
    assert home.resolve() not in removed


def test_stop_sigterms_lock_pid(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "workgraph.daemon.plist_path",
        lambda home=None, **_: tmp_path / "missing.plist",
    )
    lock = InstanceLock(tmp_path)
    lock.acquire()
    terms: list[int] = []
    real_kill = os.kill

    def fake_kill(pid: int, sig: int) -> None:
        if sig == 0:
            real_kill(pid, 0)
            return
        terms.append(sig)

    monkeypatch.setattr("workgraph.daemon.os.kill", fake_kill)
    stop_daemon(tmp_path, home=tmp_path)
    assert terms == [15]
    lock.release()


def test_stop_bootouts_when_plist_installed(tmp_path: Path, monkeypatch: Any) -> None:
    """KeepAlive-safe stop: bootout the LaunchAgent; never launchctl kill."""
    home = tmp_path / "home"
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    dest = agents / f"{LAUNCH_AGENT_LABEL}.plist"
    dest.write_text("<plist/>", encoding="utf-8")
    monkeypatch.setattr(
        "workgraph.daemon.get_platform",
        lambda: PosixPlatform("darwin", env={"HOME": str(home)}),
    )
    bootout = MagicMock()
    kill_mock = MagicMock()
    loaded_calls = {"n": 0}

    def fake_loaded(**_: Any) -> bool:
        # First probe (was_loaded) True; after bootout attempts, False.
        loaded_calls["n"] += 1
        return loaded_calls["n"] == 1

    monkeypatch.setattr("workgraph.daemon._launchctl_bootout", bootout)
    monkeypatch.setattr("workgraph.daemon.launch_agent_loaded", fake_loaded)
    monkeypatch.setattr(
        "workgraph.daemon.probe_status",
        lambda _d, **_k: type(
            "S",
            (),
            {
                "state": DaemonState.NOT_RUNNING,
                "pid": None,
            },
        )(),
    )
    # Ensure we never fall through to SIGTERM / kill helpers.
    monkeypatch.setattr("workgraph.daemon.os.kill", kill_mock)

    stop_daemon(tmp_path / "data", home=home, settle_seconds=0.01)
    assert bootout.call_count >= 1
    kill_mock.assert_not_called()
    assert dest.is_file()  # plist remains after stop


def test_start_bootstraps_when_not_loaded(tmp_path: Path, monkeypatch: Any) -> None:
    home = tmp_path / "home"
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    dest = agents / f"{LAUNCH_AGENT_LABEL}.plist"
    dest.write_text("<plist/>", encoding="utf-8")
    monkeypatch.setattr(
        "workgraph.daemon.get_platform",
        lambda: PosixPlatform("darwin", env={"HOME": str(home)}),
    )
    bootstrap = MagicMock()
    kickstart = MagicMock()
    monkeypatch.setattr("workgraph.daemon._launchctl_enable", MagicMock())
    monkeypatch.setattr("workgraph.daemon._launchctl_bootstrap", bootstrap)
    monkeypatch.setattr("workgraph.daemon._launchctl_kickstart", kickstart)
    # start_daemon decides via _settle_loaded (Investigation 018), not a raw
    # launch_agent_loaded() snapshot — stub the decision directly so this
    # test exercises start_daemon's branch, not _settle_loaded's own timing.
    monkeypatch.setattr("workgraph.daemon._settle_loaded", lambda **_: False)

    start_daemon(home=home)
    bootstrap.assert_called_once_with(dest, label=LAUNCH_AGENT_LABEL)
    kickstart.assert_not_called()


def test_start_kickstarts_when_already_loaded(tmp_path: Path, monkeypatch: Any) -> None:
    home = tmp_path / "home"
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / f"{LAUNCH_AGENT_LABEL}.plist").write_text("<plist/>", encoding="utf-8")
    monkeypatch.setattr(
        "workgraph.daemon.get_platform",
        lambda: PosixPlatform("darwin", env={"HOME": str(home)}),
    )
    bootstrap = MagicMock()
    kickstart = MagicMock()
    monkeypatch.setattr("workgraph.daemon._launchctl_enable", MagicMock())
    monkeypatch.setattr("workgraph.daemon._launchctl_bootstrap", bootstrap)
    monkeypatch.setattr("workgraph.daemon._launchctl_kickstart", kickstart)
    # start_daemon decides via _settle_loaded (Investigation 018), not a raw
    # launch_agent_loaded() snapshot — stub the decision directly so this
    # test exercises start_daemon's branch, not _settle_loaded's own timing.
    monkeypatch.setattr("workgraph.daemon._settle_loaded", lambda **_: True)

    start_daemon(home=home)
    kickstart.assert_called_once_with(force_restart=False, label=LAUNCH_AGENT_LABEL)
    bootstrap.assert_not_called()


def test_settle_loaded_returns_false_immediately_when_never_loaded(
    monkeypatch: Any,
) -> None:
    """Common case: not loaded at all — no wait, single check."""
    calls = {"n": 0}

    def fake_loaded(**_: Any) -> bool:
        calls["n"] += 1
        return False

    monkeypatch.setattr("workgraph.daemon.launch_agent_loaded", fake_loaded)
    assert _settle_loaded(label=LAUNCH_AGENT_LABEL, timeout=1.0, poll=0.1) is False
    assert calls["n"] == 1


def test_settle_loaded_detects_stale_true_from_recent_bootout(
    monkeypatch: Any,
) -> None:
    """Investigation 018: a `True` reading that clears within the settle
    window is stale (the label's own recent bootout still draining) — treat
    it as not-really-loaded so the caller bootstraps fresh instead of
    kickstarting a registration that's mid-teardown."""
    calls = {"n": 0}

    def fake_loaded(**_: Any) -> bool:
        calls["n"] += 1
        return calls["n"] <= 2  # True, True, then False

    monkeypatch.setattr("workgraph.daemon.launch_agent_loaded", fake_loaded)
    monkeypatch.setattr("workgraph.daemon.time.sleep", lambda _seconds: None)
    assert _settle_loaded(label=LAUNCH_AGENT_LABEL, timeout=1.0, poll=0.01) is False
    assert calls["n"] == 3


def test_settle_loaded_confirms_stable_true_as_genuinely_loaded(
    monkeypatch: Any,
) -> None:
    """A reading that stays `True` for the whole settle window is genuinely
    loaded — the caller should kickstart, not bootstrap."""
    monkeypatch.setattr("workgraph.daemon.launch_agent_loaded", lambda **_: True)
    assert _settle_loaded(label=LAUNCH_AGENT_LABEL, timeout=0.05, poll=0.01) is True


def test_resolve_workgraph_executable_non_venv_which_hit_uses_it(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Non-``.venv`` shim wins over the ``sys.executable -m workgraph``
    fallback — the shape a real ``uv tool install`` (or pipx) shim takes,
    e.g. ``~/.local/bin/workgraph`` (Investigation 025 candidate (a), landed
    as the documented install path in README.md's "Install workgraph"
    section). ``mcp_init.generate_workgraph_entry`` calls this exact
    function for its ``command`` field (see ``mcp_init.py``), so this single
    test covers both the LaunchAgent (``watch_program_argv``) and mcp-init
    consumers — they share one resolution rule, not two that could drift."""
    global_shim = tmp_path / "home" / ".local" / "bin" / "workgraph"
    global_shim.parent.mkdir(parents=True)
    global_shim.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda _name: str(global_shim))
    assert resolve_workgraph_executable() == [str(global_shim.resolve())]


def test_resolve_workgraph_executable_venv_which_hit_falls_back(
    tmp_path: Path, monkeypatch: Any
) -> None:
    venv_shim = tmp_path / "proj" / ".venv" / "bin" / "workgraph"
    venv_shim.parent.mkdir(parents=True)
    venv_shim.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda _name: str(venv_shim))
    assert resolve_workgraph_executable() == [sys.executable, "-m", "workgraph"]


def test_resolve_workgraph_executable_no_which_hit_falls_back(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda _name: None)
    assert resolve_workgraph_executable() == [sys.executable, "-m", "workgraph"]


def test_default_daemon_config_text_pins_symlink_not_versioned_target(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Regression (2026-07-31): a self-updating tool like ``codegraph``
    exposes a stable symlink (``~/.local/bin/codegraph``) that gets
    repointed at a new versioned real binary on each self-update, with the
    old versioned directory removed. Pinning ``Path(which_result).resolve()``
    into ``config.toml`` bakes in today's versioned real target instead of
    the stable symlink; the very next self-update leaves the daemon
    referencing a deleted path and it crash-loops (``ToolNotFoundError`` out
    of ``prepare_watch_app``, confirmed via ``__main__.py``'s
    ``_cmd_watch``). The pinned value must be the symlink path itself."""
    home = tmp_path / "home"
    versions = home / ".codegraph" / "versions"
    v1 = versions / "v1.2.0" / "bin"
    v1.mkdir(parents=True)
    v1_binary = v1 / "codegraph"
    v1_binary.write_text("#!/bin/sh\n", encoding="utf-8")
    v1_binary.chmod(0o755)

    stable_bin_dir = home / ".local" / "bin"
    stable_bin_dir.mkdir(parents=True)
    symlink = stable_bin_dir / "codegraph"
    symlink.symlink_to(v1_binary)

    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda name: str(symlink))
    text = default_daemon_config_text()
    assert f'binary = "{symlink}"' in text
    assert str(v1_binary) not in text

    # Simulate a self-update: repoint the symlink at a new version, delete the old.
    v2 = versions / "v1.5.0" / "bin"
    v2.mkdir(parents=True)
    v2_binary = v2 / "codegraph"
    v2_binary.write_text("#!/bin/sh\n", encoding="utf-8")
    v2_binary.chmod(0o755)
    symlink.unlink()
    symlink.symlink_to(v2_binary)
    v1_binary.unlink()
    v1.rmdir()

    # The pinned symlink path still resolves after the self-update — proving
    # the fix survives it, not just that it picks a different string.
    resolved = resolve_tool_binary("codegraph", override=symlink)
    assert resolved == v2_binary.resolve()


def test_git_url_to_uv_install_source_https_gets_git_prefix() -> None:
    from workgraph.daemon import _git_url_to_uv_install_source

    assert (
        _git_url_to_uv_install_source("https://github.com/dream-achiever/workgraph.git")
        == "git+https://github.com/dream-achiever/workgraph.git"
    )


def test_git_url_to_uv_install_source_scp_syntax_rewritten_to_ssh() -> None:
    """ADR-0040: confirmed empirically that `uv` rejects a `git+` prefix on
    the scp-like shorthand outright (parsed as a plain file path, not a git
    URL) — it must be rewritten to `ssh://`, including for a custom
    (non-`github.com`) SSH host alias resolved via `~/.ssh/config`, exactly
    the real shape this fixes: `git@github-personal:owner/repo.git`."""
    from workgraph.daemon import _git_url_to_uv_install_source

    assert (
        _git_url_to_uv_install_source(
            "git@github-personal:dream-achiever/workgraph.git"
        )
        == "git+ssh://git@github-personal/dream-achiever/workgraph.git"
    )
    assert (
        _git_url_to_uv_install_source("git@github.com:owner/repo.git")
        == "git+ssh://git@github.com/owner/repo.git"
    )


def test_git_url_to_uv_install_source_already_ssh_url_gets_git_prefix() -> None:
    from workgraph.daemon import _git_url_to_uv_install_source

    assert (
        _git_url_to_uv_install_source("ssh://git@github.com/owner/repo.git")
        == "git+ssh://git@github.com/owner/repo.git"
    )


def test_resolve_self_update_source_reads_real_git_origin(tmp_path: Path) -> None:
    """Real subprocess, real repo — the one integration point this function
    exists for: a checkout's own `origin` becomes an installable source."""
    from workgraph.daemon import resolve_self_update_source

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:o/r.git"],
        check=True,
    )
    assert resolve_self_update_source(repo) == "git+ssh://git@github.com/o/r.git"


def test_resolve_self_update_source_none_when_no_git_repo(tmp_path: Path) -> None:
    from workgraph.daemon import resolve_self_update_source

    assert resolve_self_update_source(tmp_path) is None


def test_resolve_self_update_source_none_when_git_missing(monkeypatch: Any) -> None:
    """`git` itself unavailable: caught, not raised — same safety property
    as every other subprocess boundary in this module."""
    from workgraph.daemon import resolve_self_update_source

    def fake_run(argv: list[str], **_: Any) -> Any:
        raise FileNotFoundError("no such file: git")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    assert resolve_self_update_source() is None


def test_default_daemon_config_text_persists_self_update_source(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda _name: None)
    text = default_daemon_config_text(
        self_update_source="git+ssh://git@github.com/o/r.git"
    )
    assert 'self_update_source = "git+ssh://git@github.com/o/r.git"' in text


def test_default_daemon_config_text_omits_self_update_source_when_none(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda _name: None)
    assert "self_update_source" not in default_daemon_config_text()


def test_watch_program_argv_includes_config(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda _name: None)
    cfg = tmp_path / "c.toml"
    cfg.write_text("", encoding="utf-8")
    argv = watch_program_argv(cfg)
    assert argv[0].endswith("python") or "python" in argv[0]
    assert "-m" in argv
    assert "watch" in argv
    assert "--config" in argv
    assert str(cfg.resolve()) in argv


def test_watch_program_argv_skips_project_venv_shim(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Do not bake a disposable project ``.venv`` shim into the LaunchAgent."""
    venv_shim = tmp_path / "proj" / ".venv" / "bin" / "workgraph"
    venv_shim.parent.mkdir(parents=True)
    venv_shim.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda _name: str(venv_shim))
    cfg = tmp_path / "c.toml"
    cfg.write_text("", encoding="utf-8")
    argv = watch_program_argv(cfg)
    assert argv[0] != str(venv_shim.resolve())
    assert "-m" in argv
    assert "workgraph" in argv


def test_install_bakes_absolute_config_with_plugins_enabled(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Regression: LaunchAgent must not rely on CWD for config / plugins."""
    home = tmp_path / "home"
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    monkeypatch.setattr("workgraph.daemon.get_platform", lambda: plat)
    monkeypatch.setattr("workgraph.daemon._launchctl_bootstrap", MagicMock())

    # No --config: provision default under platform data_dir.
    config, config_path = provision_daemon_config(None, platform=plat)
    assert config_path.is_file()
    assert (
        config_path
        == (
            home / "Library" / "Application Support" / "workgraph" / "config.toml"
        ).resolve()
    )
    names = {p.name for p in config.plugins if p.enabled}
    assert names == {"codegraph", "graphify"}

    dest = install_launch_agent(
        config,
        config_path=config_path,
        platform=plat,
        home=home,
        load=False,
    )
    text = dest.read_text(encoding="utf-8")
    assert "<string>--config</string>" in text
    assert f"<string>{config_path}</string>" in text

    # Existing file must not be overwritten on re-provision.
    marker = "# keep-me\n"
    config_path.write_text(
        marker + config_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    created = ensure_daemon_config(config_path)
    assert created is False
    assert config_path.read_text(encoding="utf-8").startswith(marker)


def test_cmd_setup_non_darwin_reports_unsupported(monkeypatch: Any) -> None:
    """`workgraph setup` on Linux/Windows must not attempt any LaunchAgent
    call — it should explain the platform gap and exit non-zero, matching
    `install_launch_agent`'s own macOS-only guard rather than crashing on
    it (ADR-0006 / MILESTONES.md: Linux/Windows daemon parity not built)."""
    monkeypatch.setattr(
        "workgraph.__main__.get_platform",
        lambda: PosixPlatform("linux", env={"HOME": "/nonexistent"}),
    )
    rc = main(["setup"])
    assert rc == 2


def test_wait_daemon_responsive_polls_until_running(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Polls `probe_status` rather than trusting a single snapshot right
    after `start_daemon` returns — the process can still be mid-startup
    (same timing class `_settle_loaded` guards for `loaded`)."""
    from workgraph.__main__ import _wait_daemon_responsive
    from workgraph.daemon import DaemonStatus

    calls: list[int] = []

    def fake_probe_status(data_dir: Path, **_: Any) -> DaemonStatus:
        calls.append(1)
        responsive = len(calls) >= 3
        return DaemonStatus(
            state=DaemonState.RUNNING if responsive else DaemonState.NOT_RUNNING,
            data_dir=data_dir,
            lock_path=data_dir / "lock",
            socket_path=data_dir / "sock",
            pid=123 if responsive else None,
            responsive=responsive,
            detail="ok",
            installed=True,
            loaded=True,
            data_dir_exists=True,
        )

    monkeypatch.setattr("workgraph.__main__.probe_status", fake_probe_status)
    monkeypatch.setattr("workgraph.__main__.time.sleep", lambda _: None)
    status = _wait_daemon_responsive(
        tmp_path, config_path=None, label=LAUNCH_AGENT_LABEL, timeout=5.0, poll=0.01
    )
    assert status.state == DaemonState.RUNNING
    assert status.responsive is True
    assert len(calls) == 3


def test_wait_daemon_responsive_times_out_without_hanging(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A daemon that never becomes responsive must return the last snapshot
    once `timeout` elapses, not loop forever."""
    from workgraph.__main__ import _wait_daemon_responsive
    from workgraph.daemon import DaemonStatus

    def never_responsive(data_dir: Path, **_: Any) -> DaemonStatus:
        return DaemonStatus(
            state=DaemonState.NOT_RUNNING,
            data_dir=data_dir,
            lock_path=data_dir / "lock",
            socket_path=data_dir / "sock",
            pid=None,
            responsive=False,
            detail="not yet",
            installed=True,
            loaded=False,
            data_dir_exists=True,
        )

    monkeypatch.setattr("workgraph.__main__.probe_status", never_responsive)
    monkeypatch.setattr("workgraph.__main__.time.sleep", lambda _: None)
    monotonic_values = iter([0.0, 0.01, 0.02, 10.0])
    monkeypatch.setattr(
        "workgraph.__main__.time.monotonic", lambda: next(monotonic_values, 10.0)
    )
    status = _wait_daemon_responsive(
        tmp_path, config_path=None, label=LAUNCH_AGENT_LABEL, timeout=5.0, poll=0.01
    )
    assert status.state == DaemonState.NOT_RUNNING
    assert status.responsive is False


# ---------------------------------------------------------------------------
# Self-update (ADR-0038)
# ---------------------------------------------------------------------------


def _fake_run_result(*, returncode: int = 0, stdout: str = "", stderr: str = "") -> Any:
    from subprocess import CompletedProcess

    return CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def test_render_plist_start_interval_omits_keep_alive() -> None:
    """The update-checker plist shape (ADR-0038): StartInterval present,
    KeepAlive absent — KeepAlive would mean "never let this exit", which is
    wrong for a periodic one-shot job."""
    text = render_plist(
        program_argv=["/usr/local/bin/workgraph", "update"],
        stdout_path=Path("/tmp/out"),
        stderr_path=Path("/tmp/err"),
        workdir=Path("/tmp"),
        label="com.workgraph.update",
        keep_alive=False,
        run_at_load=True,
        start_interval_seconds=86400,
    )
    assert "<key>StartInterval</key>" in text
    assert "<integer>86400</integer>" in text
    assert "<key>KeepAlive</key>" not in text
    assert "<key>RunAtLoad</key>" in text


def test_install_update_checker_launch_agent_writes_start_interval_plist(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from workgraph.daemon import install_update_checker_launch_agent

    home = tmp_path / "home"
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    monkeypatch.setattr(
        "workgraph.daemon.resolve_workgraph_executable",
        lambda: [sys.executable, "-m", "workgraph"],
    )
    label = "com.workgraph.update.test"
    dest = install_update_checker_launch_agent(
        platform=plat, home=home, label=label, interval_seconds=3600
    )
    assert dest.is_file()
    text = dest.read_text(encoding="utf-8")
    assert f"<string>{label}</string>" in text
    assert "<key>StartInterval</key>" in text
    assert "<integer>3600</integer>" in text
    assert "<key>KeepAlive</key>" not in text
    assert "<string>update</string>" in text


def test_check_and_apply_self_update_no_change(monkeypatch: Any) -> None:
    """Install command succeeds but the fresh version matches — no restart,
    reported as not-updated."""
    from workgraph.daemon import (
        SelfUpdateResult,
        __version__,
        check_and_apply_self_update,
    )

    run_calls: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> Any:
        run_calls.append(argv)
        return _fake_run_result(returncode=0, stdout=__version__)

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    stop_mock = MagicMock()
    start_mock = MagicMock()
    monkeypatch.setattr("workgraph.daemon.stop_daemon", stop_mock)
    monkeypatch.setattr("workgraph.daemon.start_daemon", start_mock)

    result: SelfUpdateResult = check_and_apply_self_update(
        install_cmd=["fake-uv", "tool", "install", "--force", "git+https://x"]
    )
    assert result.updated is False
    assert result.new_version == __version__
    assert result.previous_version == __version__
    assert result.restarted is False
    stop_mock.assert_not_called()
    start_mock.assert_not_called()
    # Both the install command and the fresh-version read happened.
    assert len(run_calls) == 2
    assert run_calls[0] == ["fake-uv", "tool", "install", "--force", "git+https://x"]


def test_check_and_apply_self_update_install_command_fails(monkeypatch: Any) -> None:
    """Non-zero exit from the install command: safety property — never
    crash, never restart, report the failure."""
    from workgraph.daemon import check_and_apply_self_update

    def fake_run(argv: list[str], **_: Any) -> Any:
        return _fake_run_result(returncode=1, stderr="network is down")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    stop_mock = MagicMock()
    start_mock = MagicMock()
    monkeypatch.setattr("workgraph.daemon.stop_daemon", stop_mock)
    monkeypatch.setattr("workgraph.daemon.start_daemon", start_mock)

    result = check_and_apply_self_update(install_cmd=["fake-uv", "tool", "install"])
    assert result.updated is False
    assert result.new_version is None
    assert "network is down" in result.detail
    stop_mock.assert_not_called()
    start_mock.assert_not_called()


def test_check_and_apply_self_update_install_command_raises_oserror(
    monkeypatch: Any,
) -> None:
    """`uv` missing on PATH (or any subprocess-launch failure): caught, not
    raised — same safety property as a non-zero exit."""
    from workgraph.daemon import check_and_apply_self_update

    def fake_run(argv: list[str], **_: Any) -> Any:
        raise FileNotFoundError("no such file: fake-uv")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    result = check_and_apply_self_update(install_cmd=["fake-uv"])
    assert result.updated is False
    assert result.new_version is None
    assert "no such file" in result.detail


def test_check_and_apply_self_update_unreadable_fresh_version_is_not_updated(
    monkeypatch: Any,
) -> None:
    """Install succeeds but the fresh-subprocess version read fails: treat as
    "could not confirm", never as "changed"."""
    from workgraph.daemon import check_and_apply_self_update

    call_count = {"n": 0}

    def fake_run(argv: list[str], **_: Any) -> Any:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return _fake_run_result(returncode=0)
        return _fake_run_result(returncode=1, stderr="boom")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    stop_mock = MagicMock()
    start_mock = MagicMock()
    monkeypatch.setattr("workgraph.daemon.stop_daemon", stop_mock)
    monkeypatch.setattr("workgraph.daemon.start_daemon", start_mock)

    result = check_and_apply_self_update(install_cmd=["fake-uv"])
    assert result.updated is False
    assert result.new_version is None
    stop_mock.assert_not_called()
    start_mock.assert_not_called()


def test_check_and_apply_self_update_applies_and_restarts_when_installed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Version genuinely changed and a LaunchAgent is installed under this
    label: stop then start, in that order, reported as restarted=True."""
    from workgraph.daemon import __version__, check_and_apply_self_update

    call_count = {"n": 0}

    def fake_run(argv: list[str], **_: Any) -> Any:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return _fake_run_result(returncode=0)
        return _fake_run_result(returncode=0, stdout="9.9.9-new")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    monkeypatch.setattr(
        "workgraph.daemon.get_platform",
        lambda: PosixPlatform("darwin", env={"HOME": str(tmp_path)}),
    )
    monkeypatch.setattr("workgraph.daemon.launch_agent_installed", lambda **_: True)
    monkeypatch.setattr(
        "workgraph.daemon.load_daemon_cli_config",
        lambda *_a, **_k: (ConfigManager().load_defaults(), None),
    )
    order: list[str] = []
    monkeypatch.setattr(
        "workgraph.daemon.stop_daemon", lambda *_a, **_k: order.append("stop")
    )
    monkeypatch.setattr(
        "workgraph.daemon.start_daemon", lambda *_a, **_k: order.append("start")
    )

    result = check_and_apply_self_update(install_cmd=["fake-uv"])
    assert result.updated is True
    assert result.new_version == "9.9.9-new"
    assert result.previous_version == __version__
    assert result.restarted is True
    assert order == ["stop", "start"]


def test_check_and_apply_self_update_applies_but_skips_restart_when_not_installed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Version changed but no LaunchAgent is installed under this label
    (e.g. a plain `uv tool install` user who never ran `workgraph setup`):
    report updated=True, restarted=False, and never touch stop/start."""
    from workgraph.daemon import check_and_apply_self_update

    call_count = {"n": 0}

    def fake_run(argv: list[str], **_: Any) -> Any:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return _fake_run_result(returncode=0)
        return _fake_run_result(returncode=0, stdout="9.9.9-new")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    monkeypatch.setattr(
        "workgraph.daemon.get_platform",
        lambda: PosixPlatform("darwin", env={"HOME": str(tmp_path)}),
    )
    monkeypatch.setattr("workgraph.daemon.launch_agent_installed", lambda **_: False)
    stop_mock = MagicMock()
    start_mock = MagicMock()
    monkeypatch.setattr("workgraph.daemon.stop_daemon", stop_mock)
    monkeypatch.setattr("workgraph.daemon.start_daemon", start_mock)

    result = check_and_apply_self_update(install_cmd=["fake-uv"])
    assert result.updated is True
    assert result.restarted is False
    stop_mock.assert_not_called()
    start_mock.assert_not_called()


def test_check_and_apply_self_update_restart_failure_does_not_raise(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A restart exception (e.g. launchctl bootstrap failure) must be caught
    and reported, never propagated — the version-changed report still wins,
    with the restart failure folded into `detail`."""
    from workgraph.daemon import check_and_apply_self_update

    call_count = {"n": 0}

    def fake_run(argv: list[str], **_: Any) -> Any:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return _fake_run_result(returncode=0)
        return _fake_run_result(returncode=0, stdout="9.9.9-new")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    monkeypatch.setattr(
        "workgraph.daemon.get_platform",
        lambda: PosixPlatform("darwin", env={"HOME": str(tmp_path)}),
    )
    monkeypatch.setattr("workgraph.daemon.launch_agent_installed", lambda **_: True)
    monkeypatch.setattr(
        "workgraph.daemon.load_daemon_cli_config",
        lambda *_a, **_k: (ConfigManager().load_defaults(), None),
    )
    monkeypatch.setattr(
        "workgraph.daemon.stop_daemon",
        MagicMock(side_effect=RuntimeError("launchctl bootout failed")),
    )
    start_mock = MagicMock()
    monkeypatch.setattr("workgraph.daemon.start_daemon", start_mock)

    result = check_and_apply_self_update(install_cmd=["fake-uv"])
    assert result.updated is True
    assert result.restarted is False
    assert "launchctl bootout failed" in result.detail
    start_mock.assert_not_called()


def test_update_external_tools_upgrades_both_when_present(monkeypatch: Any) -> None:
    """ADR-0039: both tools present on PATH — each gets its own upgrade
    command invoked, independently reported."""
    from workgraph.daemon import update_external_tools

    run_calls: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> Any:
        run_calls.append(argv)
        return _fake_run_result(returncode=0, stdout="upgraded ok")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    monkeypatch.setattr(
        "workgraph.daemon.shutil.which", lambda name: f"/usr/local/bin/{name}"
    )

    results = update_external_tools()
    assert [r.tool_name for r in results] == ["codegraph", "graphify"]
    assert all(r.ok for r in results)
    assert [
        c for c in run_calls if "--version" not in c and c != ["uv", "tool", "dir"]
    ] == [
        ["codegraph", "upgrade"],
        ["uv", "tool", "upgrade", "graphifyy"],
    ]


def test_update_external_tools_skips_missing_binary(monkeypatch: Any) -> None:
    """A tool not installed at all: skipped, reported not-ok, never raises —
    and the other tool is still attempted."""
    from workgraph.daemon import update_external_tools

    run_calls: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> Any:
        run_calls.append(argv)
        return _fake_run_result(returncode=0)

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    monkeypatch.setattr(
        "workgraph.daemon.shutil.which",
        lambda name: None if name == "codegraph" else f"/usr/local/bin/{name}",
    )

    results = update_external_tools()
    by_name = {r.tool_name: r for r in results}
    assert by_name["codegraph"].ok is False
    assert "not found on PATH" in by_name["codegraph"].detail
    assert by_name["graphify"].ok is True
    # codegraph was skipped before ever spawning a subprocess for it.
    assert [
        c for c in run_calls if "--version" not in c and c != ["uv", "tool", "dir"]
    ] == [["uv", "tool", "upgrade", "graphifyy"]]
    assert ["codegraph", "--version"] not in run_calls


def test_update_external_tools_one_failure_does_not_block_the_other(
    monkeypatch: Any,
) -> None:
    """codegraph's upgrade exits non-zero: reported failed, but graphify's
    upgrade still runs and succeeds — independent, best-effort per tool."""
    from workgraph.daemon import update_external_tools

    def fake_run(argv: list[str], **_: Any) -> Any:
        if argv[0] == "codegraph":
            return _fake_run_result(returncode=1, stderr="network is down")
        return _fake_run_result(returncode=0, stdout="graphifyy 0.9.30 -> 0.9.54")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    monkeypatch.setattr(
        "workgraph.daemon.shutil.which", lambda name: f"/usr/local/bin/{name}"
    )

    results = update_external_tools()
    by_name = {r.tool_name: r for r in results}
    assert by_name["codegraph"].ok is False
    assert "network is down" in by_name["codegraph"].detail
    assert by_name["graphify"].ok is True


def test_update_external_tools_subprocess_raise_does_not_propagate(
    monkeypatch: Any,
) -> None:
    """A launch failure (e.g. binary vanished between the PATH check and the
    call) is caught, not raised — same safety property as self-update."""
    from workgraph.daemon import update_external_tools

    def fake_run(argv: list[str], **_: Any) -> Any:
        raise FileNotFoundError(f"no such file: {argv[0]}")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    monkeypatch.setattr(
        "workgraph.daemon.shutil.which", lambda name: f"/usr/local/bin/{name}"
    )

    results = update_external_tools()
    assert all(not r.ok for r in results)
    assert all("no such file" in r.detail for r in results)


def test_cmd_update_prints_result_and_returns_zero_on_success(monkeypatch: Any) -> None:
    from workgraph.config import ConfigManager
    from workgraph.daemon import ExternalToolUpdateResult, SelfUpdateResult

    monkeypatch.setattr(
        "workgraph.__main__.load_daemon_cli_config",
        lambda *_a, **_k: (ConfigManager().load_defaults(), None),
    )
    monkeypatch.setattr(
        "workgraph.__main__.check_and_apply_self_update",
        lambda **_: SelfUpdateResult(
            updated=True,
            previous_version="1.0.0",
            new_version="1.1.0",
            detail="updated 1.0.0 -> 1.1.0",
            restarted=True,
        ),
    )
    monkeypatch.setattr(
        "workgraph.__main__.update_external_tools",
        lambda **_: (
            ExternalToolUpdateResult("codegraph", True, "upgraded"),
            ExternalToolUpdateResult("graphify", True, "upgraded"),
        ),
    )
    rc = main(["update"])
    assert rc == 0


def test_cmd_update_uses_persisted_self_update_source(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """ADR-0040: a persisted `self_update_source` override becomes the
    `uv tool install --force <source>` argv passed to
    `check_and_apply_self_update` — not the hardcoded public default."""
    from workgraph.config import config_from_mapping
    from workgraph.daemon import SelfUpdateResult

    config = config_from_mapping(
        {"self_update_source": "git+ssh://git@github-personal/o/r.git"}
    )
    monkeypatch.setattr(
        "workgraph.__main__.load_daemon_cli_config",
        lambda *_a, **_k: (config, tmp_path / "config.toml"),
    )
    captured: dict[str, Any] = {}

    def fake_check(**kwargs: Any) -> SelfUpdateResult:
        captured.update(kwargs)
        return SelfUpdateResult(
            updated=False,
            previous_version="1.0.0",
            new_version="1.0.0",
            detail="already up to date (1.0.0)",
        )

    monkeypatch.setattr("workgraph.__main__.check_and_apply_self_update", fake_check)
    monkeypatch.setattr("workgraph.__main__.update_external_tools", lambda **_: ())

    assert main(["update"]) == 0
    assert captured["install_cmd"] == [
        "uv",
        "tool",
        "install",
        "--force",
        "git+ssh://git@github-personal/o/r.git",
    ]


def test_cmd_update_falls_back_to_default_when_no_persisted_source(
    monkeypatch: Any,
) -> None:
    """No `self_update_source` in config: pass `install_cmd=None` through,
    letting `check_and_apply_self_update` use its own hardcoded default —
    unchanged behavior from before ADR-0040."""
    from workgraph.config import ConfigManager
    from workgraph.daemon import SelfUpdateResult

    monkeypatch.setattr(
        "workgraph.__main__.load_daemon_cli_config",
        lambda *_a, **_k: (ConfigManager().load_defaults(), None),
    )
    captured: dict[str, Any] = {}

    def fake_check(**kwargs: Any) -> SelfUpdateResult:
        captured.update(kwargs)
        return SelfUpdateResult(
            updated=False,
            previous_version="1.0.0",
            new_version="1.0.0",
            detail="already up to date (1.0.0)",
        )

    monkeypatch.setattr("workgraph.__main__.check_and_apply_self_update", fake_check)
    monkeypatch.setattr("workgraph.__main__.update_external_tools", lambda **_: ())

    assert main(["update"]) == 0
    assert captured["install_cmd"] is None


def test_cmd_update_returns_nonzero_when_check_could_not_complete(
    monkeypatch: Any,
) -> None:
    from workgraph.config import ConfigManager
    from workgraph.daemon import SelfUpdateResult

    monkeypatch.setattr(
        "workgraph.__main__.load_daemon_cli_config",
        lambda *_a, **_k: (ConfigManager().load_defaults(), None),
    )
    monkeypatch.setattr(
        "workgraph.__main__.check_and_apply_self_update",
        lambda **_: SelfUpdateResult(
            updated=False,
            previous_version="1.0.0",
            new_version=None,
            detail="install command exited 1: network is down",
            restarted=False,
        ),
    )
    monkeypatch.setattr("workgraph.__main__.update_external_tools", lambda **_: ())
    rc = main(["update"])
    assert rc == 1


def test_cmd_update_nonzero_exit_from_external_tool_does_not_affect_return_code(
    monkeypatch: Any,
) -> None:
    """A tool's own upgrade failing (offline, not installed) is reported but
    is independent, best-effort maintenance — it must not turn a successful
    workgraph self-update check into a nonzero exit."""
    from workgraph.config import ConfigManager
    from workgraph.daemon import ExternalToolUpdateResult, SelfUpdateResult

    monkeypatch.setattr(
        "workgraph.__main__.load_daemon_cli_config",
        lambda *_a, **_k: (ConfigManager().load_defaults(), None),
    )
    monkeypatch.setattr(
        "workgraph.__main__.check_and_apply_self_update",
        lambda **_: SelfUpdateResult(
            updated=False,
            previous_version="1.0.0",
            new_version="1.0.0",
            detail="already up to date (1.0.0)",
            restarted=False,
        ),
    )
    monkeypatch.setattr(
        "workgraph.__main__.update_external_tools",
        lambda **_: (
            ExternalToolUpdateResult("codegraph", False, "network is down"),
            ExternalToolUpdateResult("graphify", True, "upgraded"),
        ),
    )
    rc = main(["update"])
    assert rc == 0


def test_cmd_daemon_uninstall_also_removes_update_checker_launch_agent(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """`workgraph daemon uninstall` must remove the paired update-checker
    LaunchAgent too (ADR-0038), not just the watch daemon's own plist.

    Same isolation pattern as
    ``test_cli_uninstall_refuses_then_confirms_against_real_repo_groups_row``:
    a fake darwin platform for data_dir/config resolution, but the plist
    itself is written/read under the real ``Path.home()`` (neither
    ``install_update_checker_launch_agent`` nor the CLI path pass a ``home``
    override) — isolated via a throwaway label instead, per
    ``WORKGRAPH_LAUNCH_AGENT_LABEL`` / ``_update_daemon_label``'s derived
    ``<label>.update`` naming, so this never touches a real production plist.
    """
    from workgraph.daemon import install_update_checker_launch_agent, plist_path

    plat = PosixPlatform("darwin", env={"HOME": str(tmp_path / "home")})
    label = "com.workgraph.watch.test-update-uninstall"
    update_label = f"{label}.update"
    monkeypatch.setenv("WORKGRAPH_LAUNCH_AGENT_LABEL", label)
    # this test checks the derived <label>.update name, not the suite override
    monkeypatch.delenv("WORKGRAPH_UPDATE_LAUNCH_AGENT_LABEL", raising=False)
    monkeypatch.setattr("workgraph.__main__.get_platform", lambda: plat)
    monkeypatch.setattr("workgraph.daemon.get_platform", lambda: plat)
    monkeypatch.setattr("workgraph.daemon._launchctl_bootout", MagicMock())
    monkeypatch.setattr(
        "workgraph.daemon.resolve_workgraph_executable",
        lambda: [sys.executable, "-m", "workgraph"],
    )

    update_dest = plist_path(label=update_label)
    try:
        install_update_checker_launch_agent(platform=plat, label=update_label)
        assert update_dest.is_file()

        rc = main(["daemon", "uninstall", "--no-load"])
        assert rc == 0
        assert not update_dest.is_file()
    finally:
        update_dest.unlink(missing_ok=True)


# --- ADR-0041: reindex after a codegraph/graphify version change ---------


def test_update_external_tools_records_version_change(monkeypatch: Any) -> None:
    """`--version` is read before and after each upgrade; a differing pair
    sets `version_changed`, an identical pair does not."""
    from workgraph.daemon import update_external_tools

    versions = {"codegraph": iter(["1.6.2", "1.7.0"]), "graphify": iter(["0.9.54"] * 2)}

    def fake_run(argv: list[str], **_: Any) -> Any:
        if argv[-1] == "--version":
            return _fake_run_result(stdout=f"{next(versions[argv[0]])}\n")
        return _fake_run_result(stdout="ok")

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda n: f"/bin/{n}")

    by_name = {r.tool_name: r for r in update_external_tools()}
    assert by_name["codegraph"].previous_version == "1.6.2"
    assert by_name["codegraph"].new_version == "1.7.0"
    assert by_name["codegraph"].version_changed is True
    assert by_name["graphify"].version_changed is False


def test_version_changed_false_when_a_version_is_unreadable() -> None:
    from workgraph.daemon import ExternalToolUpdateResult

    assert not ExternalToolUpdateResult(
        "codegraph", True, "", None, "1.7.0"
    ).version_changed
    assert not ExternalToolUpdateResult(
        "codegraph", True, "", "1.6.2", None
    ).version_changed


def test_reindex_repos_only_touches_indexed_repos(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """codegraph: `index -f` only where `.codegraph/` exists; graphify:
    `update --force` only where `graphify-out/graph.json` exists. Missing
    paths and unindexed repos are skipped, never initialised."""
    from workgraph.daemon import reindex_repos

    cg = tmp_path / "cg"
    (cg / ".codegraph").mkdir(parents=True)
    (cg / ".codegraph" / "codegraph.db").write_bytes(b"")
    broken = tmp_path / "broken"  # index folder without a database
    (broken / ".codegraph").mkdir(parents=True)
    gf = tmp_path / "gf"
    (gf / "graphify-out").mkdir(parents=True)
    (gf / "graphify-out" / "graph.json").write_text("{}")
    plain = tmp_path / "plain"
    plain.mkdir()
    gone = tmp_path / "gone"

    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> Any:
        calls.append(argv)
        return _fake_run_result()

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    repos = [cg, broken, gf, plain, gone]

    cg_results = reindex_repos("codegraph", repos)
    gf_results = reindex_repos("graphify", repos)
    assert [r.repo_path for r in cg_results] == [cg, broken]
    assert [r.repo_path for r in gf_results] == [gf]
    assert calls == [
        ["codegraph", "index", "-f", "-q", str(cg)],
        # `index` refuses a folder without a database; `init` rebuilds it.
        ["codegraph", "init", str(broken)],
        ["graphify", "update", str(gf), "--force"],
    ]


def test_reindex_repos_one_failure_does_not_block_the_rest(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from workgraph.daemon import reindex_repos

    repos = []
    for name in ("a", "b", "c"):
        (tmp_path / name / ".codegraph").mkdir(parents=True)
        repos.append(tmp_path / name)

    def fake_run(argv: list[str], **_: Any) -> Any:
        if argv[-1].endswith("/a"):
            raise subprocess.TimeoutExpired(argv, 1)
        if argv[-1].endswith("/b"):
            return _fake_run_result(returncode=2, stderr="lock held")
        return _fake_run_result()

    monkeypatch.setattr("workgraph.daemon.subprocess.run", fake_run)
    results = reindex_repos("codegraph", repos)
    assert [r.ok for r in results] == [False, False, True]
    assert "lock held" in results[1].detail


def _patch_update_cli(monkeypatch: Any, tool_results: tuple[Any, ...]) -> list[Any]:
    from workgraph.daemon import SelfUpdateResult

    monkeypatch.setattr(
        "workgraph.__main__.load_daemon_cli_config",
        lambda *_a, **_k: (ConfigManager().load_defaults(), None),
    )
    monkeypatch.setattr(
        "workgraph.__main__.check_and_apply_self_update",
        lambda **_: SelfUpdateResult(False, "1.0.0", "1.0.0", "up to date"),
    )
    monkeypatch.setattr(
        "workgraph.__main__.update_external_tools", lambda **_: tool_results
    )
    reindex_calls: list[Any] = []
    monkeypatch.setattr(
        "workgraph.__main__._start_background_reindex",
        lambda _cfg, tools, _cp: reindex_calls.append(("background", tools)),
    )
    monkeypatch.setattr(
        "workgraph.__main__._run_reindex",
        lambda _cfg, tools: reindex_calls.append(("foreground", tools)) or 0,
    )
    return reindex_calls


def test_cmd_update_reindexes_only_the_tool_whose_version_changed(
    monkeypatch: Any,
) -> None:
    from workgraph.daemon import ExternalToolUpdateResult

    calls = _patch_update_cli(
        monkeypatch,
        (
            ExternalToolUpdateResult("codegraph", True, "ok", "1.6.2", "1.7.0"),
            ExternalToolUpdateResult("graphify", True, "ok", "0.9.54", "0.9.54"),
        ),
    )
    assert main(["update"]) == 0
    assert calls == [("background", ["codegraph"])]


def test_cmd_update_no_version_change_means_no_reindex(monkeypatch: Any) -> None:
    from workgraph.daemon import ExternalToolUpdateResult

    calls = _patch_update_cli(
        monkeypatch,
        (
            ExternalToolUpdateResult("codegraph", True, "ok", "1.6.2", "1.6.2"),
            ExternalToolUpdateResult("graphify", False, "offline", "0.9.54", "0.9.54"),
        ),
    )
    assert main(["update"]) == 0
    assert calls == []


def test_cmd_update_force_reindex_rebuilds_both(monkeypatch: Any) -> None:
    from workgraph.daemon import ExternalToolUpdateResult

    calls = _patch_update_cli(
        monkeypatch,
        (
            ExternalToolUpdateResult("codegraph", True, "ok", "1.6.2", "1.6.2"),
            ExternalToolUpdateResult("graphify", True, "ok", "0.9.54", "0.9.54"),
        ),
    )
    assert main(["update", "--force-reindex"]) == 0
    assert calls == [("background", ["codegraph", "graphify"])]


def test_cmd_update_foreground_flag_runs_inline(monkeypatch: Any) -> None:
    from workgraph.daemon import ExternalToolUpdateResult

    calls = _patch_update_cli(
        monkeypatch,
        (ExternalToolUpdateResult("codegraph", True, "ok", "1.6.2", "1.7.0"),),
    )
    assert main(["update", "--foreground"]) == 0
    assert calls == [("foreground", ["codegraph"])]


def test_start_background_reindex_skips_when_one_is_running(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """A live pid in reindex.pid: no second background job is spawned."""
    from workgraph.__main__ import _start_background_reindex
    from workgraph.daemon import reindex_pid_path

    config = AppConfig(data_dir=tmp_path)
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        reindex_pid_path(tmp_path).write_text(f"{holder.pid}\n")
        spawn = MagicMock()
        monkeypatch.setattr("workgraph.__main__.spawn_background_reindex", spawn)
        _start_background_reindex(config, ["codegraph"], None)
        spawn.assert_not_called()
        assert "already running" in capsys.readouterr().out
    finally:
        holder.kill()
        holder.wait()


def test_spawn_background_reindex_detaches_and_logs(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """New session, stdin closed, stdout+stderr appended to the log file,
    argv re-enters this same interpreter's `workgraph reindex`."""
    from workgraph.daemon import spawn_background_reindex

    captured: dict[str, Any] = {}

    class FakePopen:
        pid = 4242

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            captured["argv"] = argv
            captured.update(kwargs)

    monkeypatch.setattr("workgraph.daemon.subprocess.Popen", FakePopen)
    log = tmp_path / "logs" / "reindex.log"
    pid = spawn_background_reindex(
        ["graphify"], log_path=log, config_path=Path("/c.toml")
    )
    assert pid == 4242
    assert captured["argv"] == [
        sys.executable,
        "-m",
        "workgraph",
        "reindex",
        "--tools",
        "graphify",
        "--config",
        "/c.toml",
    ]
    assert captured["start_new_session"] is True
    assert captured["stdin"] is subprocess.DEVNULL
    assert captured["stderr"] is subprocess.STDOUT
    assert log.exists()


def test_cmd_reindex_writes_and_removes_pidfile(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from workgraph.daemon import reindex_pid_path

    config = AppConfig(data_dir=tmp_path)
    monkeypatch.setattr(
        "workgraph.__main__.load_daemon_cli_config", lambda *_a, **_k: (config, None)
    )
    seen: dict[str, Any] = {}

    def fake_run(_cfg: Any, tools: list[str]) -> int:
        seen["pid_during"] = reindex_pid_path(tmp_path).read_text().strip()
        seen["tools"] = tools
        return 0

    monkeypatch.setattr("workgraph.__main__._run_reindex", fake_run)
    assert main(["reindex", "--tools", "codegraph"]) == 0
    assert seen == {"pid_during": str(os.getpid()), "tools": ["codegraph"]}
    assert not reindex_pid_path(tmp_path).exists()


def test_active_repo_paths_reads_discovery_store(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Real SQLite store: only ACTIVE repos are returned; no db → empty."""
    from workgraph.__main__ import _active_repo_paths
    from workgraph.discovery import RepoStore

    config = AppConfig(data_dir=tmp_path)
    assert _active_repo_paths(config) == []

    db = Database(tmp_path / "workgraph.sqlite3")
    Migrator(db).migrate()
    store = RepoStore(db)
    active = store.upsert_discovered(make_git_repo(tmp_path / "active"))
    missing = store.upsert_discovered(make_git_repo(tmp_path / "missing"))
    store.mark_missing(missing.id)
    db.close()

    assert _active_repo_paths(config) == [active.path]
