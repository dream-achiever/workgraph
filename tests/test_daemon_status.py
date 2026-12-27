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

# Some tests here load the real LaunchAgent label; with pytest-xdist they must
# share one worker with test_daemon_lifecycle_e2e.py or they race over it.
# `launchd`: launchd starts these daemons as ProcessType=Background, which
# macOS starves while every core runs other tests (5 s+ to take the lock, past
# the waits below), so scripts/check.sh runs them after the parallel run.
pytestmark = [pytest.mark.xdist_group("launchd"), pytest.mark.launchd]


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
    """install → start → status running/responsive; PID matches launchctl.

    Uses a dedicated, test-only LaunchAgent label (``TEST_LABEL``) instead of
    the real production ``com.workgraph.watch`` — a real, possibly-running
    daemon may be loaded under that label on the machine running this test
    (see Investigation 018), and bootout/bootstrap cycling it here would
    interfere with it. No backup/restore of a real plist is needed because
    this test never touches the production label at all.
    """
    import pwd
    import shutil

    from workgraph.daemon import LAUNCH_AGENT_LABEL, start_daemon

    TEST_LABEL = f"{LAUNCH_AGENT_LABEL}.test-status-e2e"

    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)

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
    # logs under the test's folder, not in the real daemon's log
    plat = PosixPlatform("darwin", env={"HOME": str(support)})
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()

    try:
        install_launch_agent(
            config,
            config_path=config_path,
            platform=plat,
            home=real_home,
            load=False,
            label=TEST_LABEL,
        )
        start_daemon(home=real_home, label=TEST_LABEL)
        status = None
        for _ in range(100):
            status = probe_status(
                support, config_path=config_path, home=real_home, label=TEST_LABEL
            )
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
            env={**os.environ, "WORKGRAPH_LAUNCH_AGENT_LABEL": TEST_LABEL},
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
            ["launchctl", "print", f"gui/{os.getuid()}/{TEST_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert printed.returncode == 0, printed.stderr
        assert f"pid = {status.pid}" in printed.stdout
    finally:
        uninstall_launch_agent(home=real_home, unload=True, label=TEST_LABEL)
        # `setup` also installs the self-update agent (ADR-0038) under
        # `<label>.update`; without this it stays loaded after the test.
        uninstall_launch_agent(
            home=real_home, unload=True, label=f"{TEST_LABEL}.update"
        )
        if support.exists():
            shutil.rmtree(support, ignore_errors=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgent is macOS-only")
def test_cli_setup_installs_and_starts_daemon_idempotently(tmp_path: Path) -> None:
    """`workgraph setup` composes provision+install+start into one CLI call:
    a fresh, never-installed label reaches running/responsive from a single
    invocation, and re-running it (already-healthy daemon) stays running
    without error — the "zero manual steps, safe to re-run" contract.
    """
    import pwd
    import shutil

    from workgraph.daemon import LAUNCH_AGENT_LABEL

    TEST_LABEL = f"{LAUNCH_AGENT_LABEL}.test-setup-e2e"
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)

    root = tmp_path / "src"
    make_git_repo(root / "app")
    support = (
        real_home / "Library" / "Application Support" / "workgraph-setup-e2e"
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
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    # `setup` starts the update agent at once. Launchd must get a program that
    # never runs a real `workgraph update` (it upgraded this machine's tools and
    # started a reindex) nor writes the real daemon's log (`--background`).
    stub = support / "bin" / "workgraph"
    stub.parent.mkdir()
    stub.write_text(
        "#!/bin/sh\n"
        '[ "$1" = update ] && exit 0\n'
        "for a do shift; "
        '[ "$a" = --background ] || set -- "$@" "$a"; done\n'
        f'exec "{sys.executable}" -m workgraph "$@"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
        "WORKGRAPH_LAUNCH_AGENT_LABEL": TEST_LABEL,
        # the label the cleanup below removes; the suite's own override stayed
        # loaded and ran a real `workgraph update`
        "WORKGRAPH_UPDATE_LAUNCH_AGENT_LABEL": f"{TEST_LABEL}.update",
    }

    def run_setup() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "workgraph", "setup", "--config", str(config_path)],
            cwd=unrelated,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    try:
        first = run_setup()
        assert first.returncode == 0, first.stdout + first.stderr
        assert "state=running" in first.stdout
        assert "responsive=True" in first.stdout
        assert "workgraph is set up" in first.stdout

        printed = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{TEST_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert printed.returncode == 0, printed.stderr

        # Re-running must not error or tear down the already-healthy daemon.
        second = run_setup()
        assert second.returncode == 0, second.stdout + second.stderr
        assert "state=running" in second.stdout
        assert "responsive=True" in second.stdout
    finally:
        from workgraph.daemon import uninstall_launch_agent

        uninstall_launch_agent(home=real_home, unload=True, label=TEST_LABEL)
        # `setup` also installs the self-update agent (ADR-0038) under
        # `<label>.update`; without this it stays loaded after the test.
        uninstall_launch_agent(
            home=real_home, unload=True, label=f"{TEST_LABEL}.update"
        )
        if support.exists():
            shutil.rmtree(support, ignore_errors=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgent is macOS-only")
def test_uninstall_daemon_respects_label_leaves_real_daemon_untouched(
    tmp_path: Path,
) -> None:
    """`uninstall_daemon` must honor `label` exactly like install/start/stop/
    status already do.

    Before this fix, `uninstall_daemon` never threaded `label` through to its
    internal `launch_agent_installed`/`uninstall_launch_agent` calls, so a
    caller isolating every other daemon subcommand under a test label would
    still have it silently bootout and delete the **real** production plist.
    This proves the real plist survives byte-for-byte (mtime + content) and
    the real daemon's PID is unchanged — not just that a `label` kwarg was
    passed somewhere.

    Uses a **fake** ``platform`` (fake HOME) for the data/log/runtime-dir
    removal side of `uninstall_daemon`: `remove_daemon_state_dirs` always
    targets the *platform-default* dirs unconditionally, regardless of
    `label` — a separate, pre-existing hazard from the one this test
    targets — so this test must never let that removal anywhere near the
    real `~/Library/Application Support/workgraph`. Only the LaunchAgent
    plist check uses the real `home`, which is the part this fix changes.
    """
    import pwd

    from workgraph.daemon import LAUNCH_AGENT_LABEL, uninstall_daemon

    TEST_LABEL = f"{LAUNCH_AGENT_LABEL}.test-uninstall-safety"
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    real_plist = real_home / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"
    test_plist = real_home / "Library" / "LaunchAgents" / f"{TEST_LABEL}.plist"

    # Snapshot real daemon state before touching anything under the isolated
    # label. If there's no real plist on this machine, that's fine too — the
    # assertions below degrade to "still absent", equally valid proof.
    real_plist_existed_before = real_plist.is_file()
    real_plist_bytes_before = (
        real_plist.read_bytes() if real_plist_existed_before else None
    )
    real_plist_mtime_before = (
        real_plist.stat().st_mtime if real_plist_existed_before else None
    )
    real_status_before = subprocess.run(
        ["launchctl", "print", f"gui/{os.getuid()}/{LAUNCH_AGENT_LABEL}"],
        capture_output=True,
        text=True,
        check=False,
    )

    fake_home = tmp_path / "fake-home"
    fake_platform = PosixPlatform("darwin", env={"HOME": str(fake_home)})
    fake_paths = fake_platform.default_paths()

    root = tmp_path / "src"
    make_git_repo(root / "app")
    fake_paths.data_dir.mkdir(parents=True, exist_ok=True)
    config_path = fake_paths.data_dir / "config.toml"
    config_path.write_text(
        "schema_version = 1\n"
        f'data_dir = "{fake_paths.data_dir}"\n'
        f'\n[discovery]\nroots = ["{root}"]\ndebounce_ms = 50\n'
        "rescan_seconds = 3600\n",
        encoding="utf-8",
    )
    config = ConfigManager().load_file(config_path)

    try:
        install_launch_agent(
            config,
            config_path=config_path,
            platform=fake_platform,
            home=real_home,
            load=True,
            label=TEST_LABEL,
        )
        status = None
        for _ in range(50):
            probe = subprocess.run(
                ["launchctl", "print", f"gui/{os.getuid()}/{TEST_LABEL}"],
                capture_output=True,
                text=True,
                check=False,
            )
            if probe.returncode == 0 and "pid = " in probe.stdout:
                status = probe
                break
            time.sleep(0.1)
        assert status is not None, "isolated test daemon never came up"
        assert test_plist.is_file()

        had_plist, removed = uninstall_daemon(
            home=real_home,
            unload=True,
            config_path=config_path,
            platform=fake_platform,
            label=TEST_LABEL,
        )
        assert had_plist is True
        assert fake_paths.data_dir.resolve() in removed

        # Functional correctness: the isolated label's own plist is gone, and
        # the fake data_dir was actually removed (proves this really ran).
        assert not test_plist.is_file()
        test_print = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{TEST_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert test_print.returncode != 0
        assert not fake_paths.data_dir.exists()

        # Safety: the REAL production plist/daemon must be exactly as it was.
        assert real_plist.is_file() == real_plist_existed_before
        if real_plist_existed_before:
            assert real_plist.read_bytes() == real_plist_bytes_before
            assert real_plist.stat().st_mtime == real_plist_mtime_before
        real_status_after = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{LAUNCH_AGENT_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert real_status_after.returncode == real_status_before.returncode
        if real_status_before.returncode == 0:
            # Same PID (if any) — proves the real job was never bootout/killed.
            before_pid = next(
                (
                    line
                    for line in real_status_before.stdout.splitlines()
                    if "pid = " in line
                ),
                None,
            )
            after_pid = next(
                (
                    line
                    for line in real_status_after.stdout.splitlines()
                    if "pid = " in line
                ),
                None,
            )
            assert before_pid == after_pid
    finally:
        subprocess.run(
            ["launchctl", "bootout", f"gui/{os.getuid()}/{TEST_LABEL}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if test_plist.is_file():
            test_plist.unlink()


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgent is macOS-only")
def test_daemon_survives_tool_self_update_r28_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real end-to-end reproduction of R28's live incident, via a real
    LaunchAgent bootstrap — not a fixture-only unit test.

    R28: ``default_daemon_config_text()`` used to pin
    ``Path(shutil.which(name)).resolve()`` for ``[tools.codegraph]``. A tool
    whose stable install location is a symlink repointed at a new versioned
    real binary on self-update (with the old version directory deleted)
    would have that self-update silently break the persisted config, since
    ``.resolve()`` bakes in the versioned target instead of the stable
    symlink. The daemon's ``_cmd_watch`` treats an enabled plugin's
    unresolvable binary as fatal (``ToolNotFoundError`` -> immediate exit),
    so the production daemon crash-looped indefinitely (2026-07-30) — this
    is the exact end-to-end shape, using a real LaunchAgent, not the
    fixture-only ``tests/test_daemon.py::
    test_default_daemon_config_text_pins_symlink_not_versioned_target``,
    which proves the *pinning* is correct but never actually starts a real
    daemon against the pinned value.

    This test uses the *current* (fixed) code and must pass. To verify it
    is a real regression test (Investigation-034 verification, see
    docs/architecture/RISKS.md), it was also run with
    ``default_daemon_config_text()``'s ``os.path.abspath`` temporarily
    reverted to ``.resolve()`` and confirmed to fail — not asserted here,
    since permanently reverting the fix in this suite would defeat its own
    purpose; the verification was a separate, temporary, non-committed
    step.
    """
    import pwd
    import shutil

    from workgraph.daemon import (
        LAUNCH_AGENT_LABEL,
        default_daemon_config_text,
        start_daemon,
    )

    TEST_LABEL = f"{LAUNCH_AGENT_LABEL}.test-r28-selfupdate"
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)

    # A fake "codegraph" install: a stable symlink pointing at a versioned
    # real binary, exactly like codegraph's real self-update scheme
    # (~/.local/bin/codegraph -> ~/.codegraph/versions/vX.Y.Z/bin/codegraph).
    tool_home = tmp_path / "tool-home"
    versions = tool_home / ".codegraph" / "versions"
    v1_bin_dir = versions / "v1.2.0" / "bin"
    v1_bin_dir.mkdir(parents=True)
    v1_binary = v1_bin_dir / "codegraph"
    v1_binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    v1_binary.chmod(0o755)
    stable_bin_dir = tool_home / ".local" / "bin"
    stable_bin_dir.mkdir(parents=True)
    codegraph_symlink = stable_bin_dir / "codegraph"
    codegraph_symlink.symlink_to(v1_binary)

    # A graphify stub that is never "self-updated" during this test — kept
    # valid throughout so any failure is isolated to codegraph specifically.
    graphify_stub = stable_bin_dir / "graphify"
    graphify_stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    graphify_stub.chmod(0o755)

    def fake_which(name: str) -> str | None:
        if name == "codegraph":
            return str(codegraph_symlink)
        if name == "graphify":
            return str(graphify_stub)
        return None

    monkeypatch.setattr("workgraph.daemon.shutil.which", fake_which)

    # Generate config *now*, while the symlink points at v1 — this is the
    # install-time pinning, exactly matching `workgraph daemon install`'s
    # real timing (config is generated once; nothing regenerates it on a
    # later self-update).
    config_text = default_daemon_config_text()
    assert f'binary = "{codegraph_symlink}"' in config_text, (
        "fixture assumption broken: config must pin the stable symlink, "
        "not a versioned target, for this test to isolate R28's failure "
        "mode specifically"
    )

    # *After* the config was already generated and pinned, simulate the real
    # self-update: repoint the symlink at a new version, delete the old
    # one — the daemon we're about to start uses the config generated
    # above, unaware anything changed, exactly matching the real incident's
    # timeline (self-update happened sometime after install; the next
    # daemon restart used the now-possibly-stale pinned path).
    v2_bin_dir = versions / "v1.5.0" / "bin"
    v2_bin_dir.mkdir(parents=True)
    v2_binary = v2_bin_dir / "codegraph"
    v2_binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    v2_binary.chmod(0o755)
    codegraph_symlink.unlink()
    codegraph_symlink.symlink_to(v2_binary)
    v1_binary.unlink()
    v1_bin_dir.rmdir()
    (versions / "v1.2.0").rmdir()

    root = tmp_path / "src"
    make_git_repo(root / "app")
    support = (
        real_home / "Library" / "Application Support" / "workgraph-r28-e2e"
    ).resolve()
    if support.exists():
        shutil.rmtree(support)
    support.mkdir(parents=True)
    config_path = support / "config.toml"
    config_text = config_text.replace(
        "schema_version = 1\n",
        "schema_version = 1\n"
        f'data_dir = "{support}"\n'
        f'\n[discovery]\nroots = ["{root}"]\ndebounce_ms = 50\n'
        "rescan_seconds = 3600\n",
        1,
    )
    config_path.write_text(config_text, encoding="utf-8")
    config = ConfigManager().load_file(config_path)
    # logs under the test's folder, not in the real daemon's log
    plat = PosixPlatform("darwin", env={"HOME": str(support)})

    try:
        install_launch_agent(
            config,
            config_path=config_path,
            platform=plat,
            home=real_home,
            load=False,
            label=TEST_LABEL,
        )
        start_daemon(home=real_home, label=TEST_LABEL)
        status = None
        for _ in range(50):
            status = probe_status(
                support, config_path=config_path, home=real_home, label=TEST_LABEL
            )
            if status.state == DaemonState.RUNNING and status.responsive:
                break
            time.sleep(0.1)
        assert status is not None
        assert status.state == DaemonState.RUNNING, (
            f"daemon never became running: detail={status.detail!r} — "
            "if this fails, check whether the codegraph binary override "
            "pinned a deleted versioned target instead of the stable "
            "symlink (R28's exact failure shape)"
        )
        assert status.responsive is True, status.detail
    finally:
        uninstall_launch_agent(home=real_home, unload=True, label=TEST_LABEL)
        # `setup` also installs the self-update agent (ADR-0038) under
        # `<label>.update`; without this it stays loaded after the test.
        uninstall_launch_agent(
            home=real_home, unload=True, label=f"{TEST_LABEL}.update"
        )
        if support.exists():
            shutil.rmtree(support, ignore_errors=True)
