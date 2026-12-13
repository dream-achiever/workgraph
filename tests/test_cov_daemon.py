# SPDX-License-Identifier: Apache-2.0
"""Daemon helpers that only run on a real Mac: launchctl calls, platform
guards, stop paths, the local-install check and state-dir safety. Every
``launchctl``/``git`` call is faked through ``subprocess.run``; nothing here
reaches launchd, a real install or the real home."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph import daemon
from workgraph.daemon import DaemonState

LABEL = "com.workgraph.test-cov"
DARWIN = SimpleNamespace(name="darwin")
LINUX = SimpleNamespace(name="linux")


class FakeRun:
    """Records argv; answers by the first matching prefix in ``codes``."""

    def __init__(self, codes: dict[tuple[str, ...], Any] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.codes = codes or {}

    def __call__(self, argv: list[str], **kw: Any) -> Any:
        self.calls.append(list(argv))
        for prefix, rc in self.codes.items():
            if tuple(argv[: len(prefix)]) == prefix:
                if isinstance(rc, BaseException):
                    raise rc
                if callable(rc):
                    rc = rc()
                if isinstance(rc, tuple):
                    return subprocess.CompletedProcess(argv, rc[0], rc[1], rc[2])
                return subprocess.CompletedProcess(argv, rc, "", "err")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def verbs(self) -> list[str]:
        return [c[1] for c in self.calls if c and c[0] == "launchctl"]


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    fake = FakeRun()
    monkeypatch.setattr(daemon.subprocess, "run", fake)
    monkeypatch.setattr(daemon.time, "sleep", lambda s: None)
    clock = iter(x * 0.5 for x in range(10_000))
    monkeypatch.setattr(daemon.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(daemon, "get_platform", lambda: DARWIN)
    return fake


# ------------------------------------------------------------------ launchctl
def test_bootstrap_ok_first_try(run: FakeRun, tmp_path: Path) -> None:
    run.codes = {("launchctl", "print"): 1}
    daemon._launchctl_bootstrap(tmp_path / "x.plist", label=LABEL)
    assert run.verbs() == ["bootout", "print", "enable", "bootstrap"]
    assert run.calls[-1][-1] == str(tmp_path / "x.plist")


def test_bootstrap_retries_then_succeeds(run: FakeRun, tmp_path: Path) -> None:
    answers = iter([5, 0])
    run.codes = {
        ("launchctl", "print"): 1,
        ("launchctl", "bootout"): 9,  # logged, not fatal
        ("launchctl", "bootstrap"): lambda: next(answers),
    }
    daemon._launchctl_bootstrap(tmp_path / "x.plist", label=LABEL)
    assert run.verbs().count("bootstrap") == 2 and run.verbs().count("bootout") == 2


def test_bootstrap_fails_twice_raises(run: FakeRun, tmp_path: Path) -> None:
    run.codes = {("launchctl", "print"): 1, ("launchctl", "bootstrap"): 5}
    with pytest.raises(RuntimeError, match="launchctl bootstrap failed: err"):
        daemon._launchctl_bootstrap(tmp_path / "x.plist", label=LABEL)


def test_bootout_and_kickstart(run: FakeRun) -> None:
    run.codes = {("launchctl", "bootout"): 7}
    daemon._launchctl_bootout(label=LABEL)  # rc 7 only logged
    assert run.calls[-1][-1].endswith(f"/{LABEL}")
    daemon._launchctl_kickstart(force_restart=True, label=LABEL)
    assert "-k" in run.calls[-1]
    run.codes = {("launchctl", "kickstart"): 113}
    with pytest.raises(RuntimeError, match="launchctl kickstart failed"):
        daemon._launchctl_kickstart(label=LABEL)


def test_loaded_reads_launchctl_print(
    run: FakeRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert daemon.launch_agent_loaded(label=LABEL) is True
    run.codes = {("launchctl", "print"): 113}
    assert daemon.launch_agent_loaded(label=LABEL) is False
    monkeypatch.setattr(daemon, "get_platform", lambda: LINUX)
    n = len(run.calls)
    assert daemon.launch_agent_loaded(label=LABEL) is False and len(run.calls) == n


# ------------------------------------------------------------------ start/stop
def test_start_daemon_paths(
    run: FakeRun, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(RuntimeError, match="LaunchAgent not installed"):
        daemon.start_daemon(home=tmp_path, label=LABEL)
    plist = daemon.plist_path(tmp_path, label=LABEL)
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>")
    daemon.start_daemon(home=tmp_path, label=LABEL)  # loaded: kickstart only
    verbs = run.verbs()
    assert verbs[0] == "enable" and verbs[-1] == "kickstart"
    assert set(verbs[1:-1]) == {"print"} and "bootstrap" not in verbs
    run.calls.clear()
    run.codes = {("launchctl", "print"): 1}
    daemon.start_daemon(home=tmp_path, label=LABEL)  # not loaded: bootstrap
    assert "bootstrap" in run.verbs()
    monkeypatch.setattr(daemon, "get_platform", lambda: LINUX)
    with pytest.raises(RuntimeError, match="macOS-only"):
        daemon.start_daemon(home=tmp_path, label=LABEL)


def _status(state: DaemonState, pid: int | None = None) -> Any:
    return SimpleNamespace(state=state, pid=pid)


def test_stop_via_launchd_bootout(
    run: FakeRun, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plist = daemon.plist_path(tmp_path, label=LABEL)
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>")
    run.codes = {("launchctl", "print"): 1}
    monkeypatch.setattr(
        daemon, "probe_status", lambda d, label: _status(DaemonState.NOT_RUNNING)
    )
    daemon.stop_daemon(tmp_path / "data", home=tmp_path, label=LABEL)
    assert run.verbs().count("bootout") == 1


def test_stop_without_plist_branches(
    run: FakeRun, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(
        daemon, "probe_status", lambda d, label: _status(DaemonState.NOT_RUNNING)
    )
    daemon.stop_daemon(data, home=tmp_path, label=LABEL)  # already stopped
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(daemon.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(daemon, "pid_is_alive", lambda pid: True)
    states = iter([_status(DaemonState.RUNNING, 4242), _status(DaemonState.STALE)])
    monkeypatch.setattr(daemon, "probe_status", lambda d, label: next(states))
    lock = daemon.lock_path_for(data)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("4242")
    daemon.stop_daemon(data, home=tmp_path, label=LABEL)
    assert killed == [(4242, 15)] and not lock.exists()
    lock.write_text("1")
    monkeypatch.setattr(daemon, "pid_is_alive", lambda pid: False)
    monkeypatch.setattr(
        daemon, "probe_status", lambda d, label: _status(DaemonState.STALE, 1)
    )
    daemon.stop_daemon(data, home=tmp_path, label=LABEL)
    assert not lock.exists()


def test_wait_until_stopped_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    monkeypatch.setattr(daemon.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        daemon, "probe_status", lambda d, label: _status(DaemonState.RUNNING, 1)
    )
    daemon._wait_until_stopped(tmp_path, timeout_seconds=0.0, label=LABEL)
    ticks = iter([0.0, 0.0, 1.0])
    monkeypatch.setattr(daemon.time, "monotonic", lambda: next(ticks, 9.0))
    daemon._wait_until_stopped(tmp_path, timeout_seconds=0.5, label=LABEL)


# ------------------------------------------------------------------ platform guards
def test_macos_only_guards(
    run: FakeRun, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(RuntimeError, match="macOS-only"):
        daemon.install_update_checker_launch_agent(
            platform=LINUX, home=tmp_path, label=LABEL  # type: ignore[arg-type]
        )
    with pytest.raises(RuntimeError, match="macOS-only"):
        daemon.install_launch_agent(
            None,  # type: ignore[arg-type]
            config_path=tmp_path / "c.toml",
            platform=LINUX,  # type: ignore[arg-type]
            home=tmp_path,
            label=LABEL,
        )
    with pytest.raises(RuntimeError, match="macOS-only"):
        daemon.uninstall_daemon(home=tmp_path, platform=LINUX, label=LABEL)  # type: ignore[arg-type]
    monkeypatch.setattr(daemon, "get_platform", lambda: LINUX)
    with pytest.raises(RuntimeError, match="macOS-only"):
        daemon.uninstall_launch_agent(home=tmp_path, label=LABEL)


def test_install_launch_agent_missing_config(run: FakeRun, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="daemon config missing"):
        daemon.install_launch_agent(
            None,  # type: ignore[arg-type]
            config_path=tmp_path / "absent.toml",
            platform=DARWIN,  # type: ignore[arg-type]
            home=tmp_path,
            label=LABEL,
        )


def test_uninstall_launch_agent_absent_and_present(
    run: FakeRun, tmp_path: Path
) -> None:
    daemon.uninstall_launch_agent(home=tmp_path, unload=False, label=LABEL)
    assert run.calls == []
    plist = daemon.plist_path(tmp_path, label=LABEL)
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>")
    daemon.uninstall_launch_agent(home=tmp_path, label=LABEL)
    assert not plist.exists() and run.verbs() == ["bootout"]


# ------------------------------------------------------------------ config/plist
def test_explicit_config_paths(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    assert daemon.resolve_daemon_config_path(cfg) == cfg.resolve()
    with pytest.raises(FileNotFoundError, match="daemon config missing"):
        daemon.load_daemon_cli_config(cfg)


def test_render_plist_calendar_watch_env(tmp_path: Path) -> None:
    text = daemon.render_plist(
        program_argv=["/bin/wg", "update"],
        stdout_path=tmp_path / "o",
        stderr_path=tmp_path / "e",
        workdir=tmp_path,
        label=LABEL,
        keep_alive=False,
        run_at_load=False,
        start_calendar_minute=7,
        start_interval_seconds=600,
        watch_paths=[tmp_path / "a&b"],
        environment={"PATH": "/usr/bin"},
    )
    assert "<key>StartCalendarInterval</key>" in text and "<integer>7</integer>" in text
    assert "<integer>600</integer>" in text and "a&amp;b" in text
    assert "<key>PATH</key>" in text and "KeepAlive" not in text


# ------------------------------------------------------------------ git helpers
def test_git_url_forms() -> None:
    f = daemon._git_url_to_uv_install_source
    assert f("https://h/x.git") == "git+https://h/x.git"
    assert f("git@host:org/x.git") == "git+ssh://git@host/org/x.git"
    assert f("/local/checkout") == "git+/local/checkout"


def test_resolve_self_update_source_empty_url(run: FakeRun, tmp_path: Path) -> None:
    assert daemon.resolve_self_update_source(tmp_path) is None
    run.codes = {("git",): (0, "git@h:o/r.git\n", "")}
    assert daemon.resolve_self_update_source(tmp_path) == "git+ssh://git@h/o/r.git"


def _receipt(home: Path, directory: Path | None) -> None:
    r = home / ".local/share/uv/tools/workgraph/uv-receipt.toml"
    r.parent.mkdir(parents=True)
    req = (
        f'{{ name = "workgraph", directory = "{directory}" }}'
        if directory
        else ('{ name = "workgraph" }')
    )
    r.write_text(f"[tool]\nrequirements = [{req}]\n")


def test_local_install_is_newer(run: FakeRun, tmp_path: Path) -> None:
    assert daemon.local_install_is_newer(tmp_path) is None  # no receipt
    home = tmp_path / "h"
    co = tmp_path / "checkout"
    (co / ".git").mkdir(parents=True)
    _receipt(home, co)
    run.codes = {("git", "-C", str(co), "status"): (0, " M a.py\n", "")}
    assert "uncommitted changes" in str(daemon.local_install_is_newer(home))
    run.codes = {
        ("git", "-C", str(co), "rev-parse", "HEAD"): (0, "bbb\n", ""),
        ("git", "-C", str(co), "rev-parse", "@{u}"): (0, "aaa\n", ""),
        ("git", "-C", str(co), "merge-base"): (0, "", ""),
    }
    assert "ahead of its upstream" in str(daemon.local_install_is_newer(home))
    run.codes[("git", "-C", str(co), "merge-base")] = (1, "", "")
    assert daemon.local_install_is_newer(home) is None
    run.codes = {("git",): subprocess.TimeoutExpired("git", 15)}
    assert daemon.local_install_is_newer(home) is None


def test_local_install_not_a_checkout(run: FakeRun, tmp_path: Path) -> None:
    home = tmp_path / "h"
    _receipt(home, None)
    assert daemon.local_install_is_newer(home) is None
    assert run.calls == []


def test_local_install_uses_env_override(
    run: FakeRun, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "h"
    co = tmp_path / "co"
    (co / ".git").mkdir(parents=True)
    _receipt(home, co)
    monkeypatch.setenv(
        "WORKGRAPH_UV_RECEIPT",
        str(home / ".local/share/uv/tools/workgraph/uv-receipt.toml"),
    )
    run.codes = {("git", "-C", str(co), "status"): (0, "M x\n", "")}
    assert daemon.local_install_is_newer() is not None


# ------------------------------------------------------------------ tools
def test_read_tool_version(run: FakeRun, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon.shutil, "which", lambda b: None)
    assert daemon.read_tool_version("nope-tool") is None
    monkeypatch.setattr(daemon.shutil, "which", lambda b: "/bin/" + b)
    run.codes = {("tool",): (0, "tool 1.2\nmore\n", "")}
    assert daemon.read_tool_version("tool") == "tool 1.2"
    run.codes = {("tool",): (2, "", "")}
    assert daemon.read_tool_version("tool") is None
    run.codes = {("tool",): OSError("gone")}
    assert daemon.read_tool_version("tool") is None


def test_reindex_argv(tmp_path: Path) -> None:
    assert daemon._reindex_argv("graphify", tmp_path) is None
    (tmp_path / "graphify-out").mkdir()
    (tmp_path / "graphify-out" / "graph.json").write_text("{}")
    assert daemon._reindex_argv("graphify", tmp_path) == [
        "graphify",
        "update",
        str(tmp_path),
        "--force",
    ]
    assert daemon._reindex_argv("other", tmp_path) is None


# ------------------------------------------------------------------ state dirs
def test_safe_state_dir_rules(tmp_path: Path) -> None:
    pp = SimpleNamespace(
        data_dir=tmp_path / "d", log_dir=tmp_path / "l", runtime_dir=tmp_path / "r"
    )
    ok = daemon._is_safe_daemon_state_dir
    assert ok(tmp_path / "d", platform_paths=pp)  # type: ignore[arg-type]
    assert ok(tmp_path / "workgraph", platform_paths=pp)  # type: ignore[arg-type]
    assert ok(tmp_path / "workgraph-dev", platform_paths=pp)  # type: ignore[arg-type]
    assert ok(tmp_path / "workgraph" / "log", platform_paths=pp)  # type: ignore[arg-type]
    assert not ok(tmp_path / "photos", platform_paths=pp)  # type: ignore[arg-type]


def test_remove_state_dirs_refuses_and_removes(tmp_path: Path) -> None:
    base = tmp_path / "Caches" / "workgraph"
    pp = SimpleNamespace(
        data_dir=tmp_path / "wg-data",
        log_dir=tmp_path / "wg-log",
        runtime_dir=base / "run",
    )
    plat = SimpleNamespace(default_paths=lambda: pp)
    (base / "run").mkdir(parents=True)
    (tmp_path / "wg-log").write_text("a file, not a dir")
    keep = tmp_path / "photos"
    keep.mkdir()
    removed = daemon.remove_daemon_state_dirs(data_dir=keep, platform=plat)  # type: ignore[arg-type]
    assert keep.exists() and not base.exists() and not (tmp_path / "wg-log").exists()
    assert base.resolve() in removed and (tmp_path / "wg-log").resolve() in removed


# ------------------------------------------------------------------ probe_status
def _lock(data: Path, text: str) -> Path:
    lock = daemon.lock_path_for(data.resolve())
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(text)
    return lock


def test_probe_status_lock_states(
    run: FakeRun, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    plist = daemon.plist_path(tmp_path, label=LABEL)
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>")
    st = daemon.probe_status(data, home=tmp_path, label=LABEL)
    assert st.state == DaemonState.NOT_RUNNING and st.detail == "no instance lock"
    assert st.installed and st.loaded
    _lock(data, "not-a-pid")
    st = daemon.probe_status(data, home=tmp_path, label=LABEL)
    assert st.state == DaemonState.STALE and "pid unreadable" in st.detail
    _lock(data, "4242")
    monkeypatch.setattr(daemon, "pid_is_alive", lambda pid: True)
    st = daemon.probe_status(data, home=tmp_path, label=LABEL)
    assert st.state == DaemonState.RUNNING and "IPC socket missing" in st.detail


def test_probe_status_ping_outcomes(
    run: FakeRun, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    _lock(data, "4242")
    sock = daemon.ipc_path_for(data.resolve())
    sock.parent.mkdir(parents=True, exist_ok=True)
    sock.write_text("")
    monkeypatch.setattr(daemon, "pid_is_alive", lambda pid: True)
    answers: list[Any] = [{"ok": True}, {"ok": False, "error": "busy"}]

    def send(path: Path, req: Any, timeout: float) -> Any:
        got = answers.pop(0)
        if isinstance(got, BaseException):
            raise got
        return got

    monkeypatch.setattr(daemon, "send_request", send)
    answers.append(OSError("refused"))
    st = daemon.probe_status(data, home=tmp_path, label=LABEL)
    assert st.responsive and st.detail == "pid 4242 responsive"
    st = daemon.probe_status(data, home=tmp_path, label=LABEL)
    assert not st.responsive and "ok=false" in st.detail
    st = daemon.probe_status(data, home=tmp_path, label=LABEL)
    assert "IPC ping failed: refused" in st.detail
    assert not st.installed and not st.loaded


# ------------------------------------------------------------------ uv tools
def _uv_pin(monkeypatch: pytest.MonkeyPatch, pinned: bool, missing: list[str]) -> None:
    from workgraph import uv_tool_pin

    monkeypatch.setattr(uv_tool_pin, "tool_dir", lambda run: Path("/t"))
    monkeypatch.setattr(uv_tool_pin, "is_pinned", lambda out: pinned)
    monkeypatch.setattr(uv_tool_pin, "missing_extras", lambda p, w, s: missing)
    monkeypatch.setattr(uv_tool_pin, "wanted_extras", lambda p, w, s: ["pdf"])


def test_ensure_uv_tool_outcomes(run: FakeRun, monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph import uv_tool_pin

    up = subprocess.CompletedProcess(["uv"], 0, "ok", "")
    _uv_pin(monkeypatch, False, [])
    assert daemon._ensure_uv_tool("graphifyy", up, 5) is None
    _uv_pin(monkeypatch, False, ["pdf"])
    monkeypatch.setattr(
        uv_tool_pin,
        "reinstall",
        lambda p, extras, run: subprocess.CompletedProcess(["uv"], 0, "", ""),
    )
    ok, detail = daemon._ensure_uv_tool("graphifyy", up, 5)  # type: ignore[misc]
    assert ok and "lacked optional extras" in detail and "added extras: pdf" in detail
    _uv_pin(monkeypatch, True, [])
    monkeypatch.setattr(
        uv_tool_pin,
        "reinstall",
        lambda p, extras, run: subprocess.CompletedProcess(["uv"], 2, "", "no net"),
    )
    ok, detail = daemon._ensure_uv_tool("graphifyy", up, 5)  # type: ignore[misc]
    assert not ok and "pinned to an old release" in detail and "no net" in detail

    def boom(p: str, extras: list[str], run: Any) -> Any:
        raise OSError("uv missing")

    monkeypatch.setattr(uv_tool_pin, "reinstall", boom)
    ok, detail = daemon._ensure_uv_tool("graphifyy", up, 5)  # type: ignore[misc]
    assert not ok and "failed to run: uv missing" in detail


def test_update_external_tools_reinstall_failure(
    run: FakeRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon.shutil, "which", lambda b: "/bin/" + b)
    monkeypatch.setattr(daemon, "read_tool_version", lambda b, **k: "v1")
    monkeypatch.setattr(
        daemon, "_ensure_uv_tool", lambda pkg, proc, t: (False, "reinstall broke")
    )
    got = {r.tool_name: r for r in daemon.update_external_tools(timeout=1)}
    assert got["graphify"].ok is False and got["graphify"].detail == "reinstall broke"
    assert got["codegraph"].ok is True


def test_read_fresh_version_nonzero(
    run: FakeRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon, "resolve_workgraph_executable", lambda: ["wg"])
    run.codes = {("wg",): (1, "", "broken")}
    assert daemon._read_fresh_version() is None
    run.codes = {("wg",): (0, "0.9.1\n", "")}
    assert daemon._read_fresh_version() == "0.9.1"
