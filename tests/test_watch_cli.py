# SPDX-License-Identifier: Apache-2.0
"""CLI tests for ``workgraph watch`` and ``workgraph daemon``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workgraph.__main__ import main
from workgraph.daemon import DaemonState, DaemonStatus
from workgraph.doctor import DataDirHealth
from workgraph.instance import InstanceConflictError


def _fake_data_dir_health(
    data_dir: Path,
    *,
    repo_group_count: int | None = 0,
    cross_repo_edge_count: int | None = 0,
) -> DataDirHealth:
    """Build a canned health snapshot for uninstall-guard tests.

    Ignores the real filesystem entirely (see `inspect_data_dir`'s own
    contract) — used to stub `workgraph.__main__.inspect_data_dir` so these
    tests never depend on whatever real `data_dir` a `--config`-less
    `load_daemon_cli_config`/`resolve_data_dir` happens to resolve to on the
    machine running them.
    """
    return DataDirHealth(
        data_dir=data_dir,
        data_dir_exists=True,
        sqlite_path=data_dir / "workgraph.sqlite3",
        sqlite_exists=True,
        schema_version=9,
        repo_group_count=repo_group_count,
        repo_group_names=None,
        cross_repo_edge_count=cross_repo_edge_count,
        latest_edge_computed_at=None,
        latest_edge_generation=None,
        failed_job_count=0,
        failed_jobs=(),
    )


def test_cmd_watch_once(monkeypatch: Any, tmp_path: Path) -> None:
    calls: list[str] = []

    class FakeApp:
        def run_once(self) -> int:
            calls.append("once")
            return 0

        def run(self) -> int:
            calls.append("run")
            return 0

    monkeypatch.setattr(
        "workgraph.__main__.prepare_watch_app",
        lambda **_kwargs: FakeApp(),
    )
    config = tmp_path / "c.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")
    assert main(["watch", "--config", str(config), "--once"]) == 0
    assert calls == ["once"]
    assert main(["watch", "--config", str(config)]) == 0
    assert calls == ["once", "run"]


def test_cmd_watch_log_level_flag_overrides_config_only_when_passed(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """ADR-0009's CLI-flag tier: ``--log-level`` must win when explicitly
    passed, and must NOT override a real config value when left at its
    argparse default (``None``) — the trap this test exists to catch."""
    captured: dict[str, Any] = {}

    class FakeApp:
        def run_once(self) -> int:
            return 0

        def run(self) -> int:
            return 0

    def fake_prepare(**kwargs: Any) -> FakeApp:
        captured["config"] = kwargs["config"]
        return FakeApp()

    monkeypatch.setattr("workgraph.__main__.prepare_watch_app", fake_prepare)
    config = tmp_path / "c.toml"
    config.write_text(
        'schema_version = 1\n[logging]\nlevel = "WARNING"\n', encoding="utf-8"
    )

    assert main(["watch", "--config", str(config), "--once"]) == 0
    assert captured["config"].logging.level == "WARNING"

    assert (
        main(["watch", "--config", str(config), "--once", "--log-level", "DEBUG"]) == 0
    )
    assert captured["config"].logging.level == "DEBUG"


def test_cmd_watch_instance_conflict(monkeypatch: Any, tmp_path: Path) -> None:
    def boom(**_kwargs: object) -> object:
        raise InstanceConflictError(
            data_dir=tmp_path,
            pid=12345,
            lock_path=tmp_path / "watch.lock",
        )

    monkeypatch.setattr("workgraph.__main__.prepare_watch_app", boom)
    config = tmp_path / "c.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")
    assert main(["watch", "--config", str(config)]) == 1


def test_cmd_watch_tool_not_found(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    from workgraph.plugins.resolve import ToolNotFoundError

    def boom(**_kwargs: object) -> object:
        raise ToolNotFoundError("codegraph")

    monkeypatch.setattr("workgraph.__main__.prepare_watch_app", boom)
    config = tmp_path / "c.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")
    assert main(["watch", "--config", str(config), "--once"]) == 1
    err = capsys.readouterr().err
    assert "codegraph" in err
    assert "not found on PATH" in err
    assert "Traceback" not in err


def test_cmd_daemon_status_exit_codes(monkeypatch: Any, tmp_path: Path) -> None:
    config = tmp_path / "c.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")

    def _status(state: DaemonState, responsive: bool = False) -> DaemonStatus:
        return DaemonStatus(
            state=state,
            data_dir=tmp_path,
            lock_path=tmp_path / "watch.lock",
            socket_path=tmp_path / "ipc.sock",
            pid=1 if state != DaemonState.NOT_RUNNING else None,
            responsive=responsive,
            detail="test",
        )

    monkeypatch.setattr(
        "workgraph.__main__.probe_status",
        lambda _d, **_kw: _status(DaemonState.NOT_RUNNING),
    )
    assert main(["daemon", "status", "--config", str(config)]) == 3

    monkeypatch.setattr(
        "workgraph.__main__.probe_status",
        lambda _d, **_kw: _status(DaemonState.STALE),
    )
    assert main(["daemon", "status", "--config", str(config)]) == 4

    monkeypatch.setattr(
        "workgraph.__main__.probe_status",
        lambda _d, **_kw: _status(DaemonState.RUNNING, responsive=True),
    )
    assert main(["daemon", "status", "--config", str(config)]) == 0

    monkeypatch.setattr(
        "workgraph.__main__.probe_status",
        lambda _d, **_kw: _status(DaemonState.RUNNING, responsive=False),
    )
    assert main(["daemon", "status", "--config", str(config)]) == 5


def test_cmd_daemon_start_requires_install(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "workgraph.__main__.start_daemon",
        lambda **_k: (_ for _ in ()).throw(RuntimeError("LaunchAgent not installed")),
    )
    assert main(["daemon", "start"]) == 1


def test_cmd_daemon_install_default_does_not_load(
    monkeypatch: Any, tmp_path: Path
) -> None:
    written: list[bool] = []

    def fake_provision(
        _config: object | None = None, **_kw: object
    ) -> tuple[object, Path]:
        return object(), tmp_path / "c.toml"

    def fake_install(_config: object, **kwargs: object) -> Path:
        written.append(bool(kwargs.get("load")))
        return tmp_path / "com.workgraph.watch.plist"

    monkeypatch.setattr("workgraph.__main__.provision_daemon_config", fake_provision)
    monkeypatch.setattr("workgraph.__main__.install_launch_agent", fake_install)
    assert main(["daemon", "install"]) == 0
    assert written == [False]
    assert main(["daemon", "install", "--load"]) == 0
    assert written == [False, True]


def test_cmd_daemon_stop_calls_stop_daemon(monkeypatch: Any, tmp_path: Path) -> None:
    calls: list[Path] = []
    cfg = tmp_path / "c.toml"
    data = tmp_path / "data"
    cfg.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "workgraph.__main__.stop_daemon",
        lambda data_dir, **_k: calls.append(data_dir),
    )
    assert main(["daemon", "stop", "--config", str(cfg)]) == 0
    assert calls == [data.resolve()]


def test_cmd_daemon_uninstall_passes_isolated_label(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """`daemon uninstall` must pass `label=` to `uninstall_daemon` exactly
    like install/start/stop/status already do — the CLI wiring side of the
    fix (the `uninstall_daemon` internals are covered by a real-launchd test
    in `test_daemon_status.py`).

    `inspect_data_dir` is stubbed (empty state) so this test's outcome does
    not depend on whatever real `data_dir` a `--config`-less resolution
    happens to find on the machine running it (R25 guard added inspection
    ahead of the call this test exercises)."""
    calls: list[dict[str, object]] = []
    monkeypatch.setenv("WORKGRAPH_LAUNCH_AGENT_LABEL", "com.workgraph.watch.test-x")
    monkeypatch.setattr(
        "workgraph.__main__.inspect_data_dir",
        lambda _d: _fake_data_dir_health(tmp_path),
    )
    monkeypatch.setattr(
        "workgraph.__main__.uninstall_daemon",
        lambda **kwargs: (calls.append(kwargs), (True, []))[1],
    )
    assert main(["daemon", "uninstall"]) == 0
    assert len(calls) == 1
    assert calls[0]["label"] == "com.workgraph.watch.test-x"


def test_cmd_daemon_uninstall_refuses_without_confirm_when_state_exists(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    """R25: uninstall must never delete a data_dir holding real
    repo_groups/cross_repo_edges without --confirm. The part that actually
    matters is that `uninstall_daemon` is never called — printing a warning
    but deleting anyway would be worse than not guarding at all."""
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "workgraph.__main__.inspect_data_dir",
        lambda _d: _fake_data_dir_health(
            tmp_path, repo_group_count=1, cross_repo_edge_count=42
        ),
    )
    monkeypatch.setattr(
        "workgraph.__main__.uninstall_daemon",
        lambda **kwargs: (calls.append(kwargs), (True, []))[1],
    )

    rc = main(["daemon", "uninstall"])
    err = capsys.readouterr().err

    assert rc == 1
    assert calls == []
    assert "repo_groups=1" in err
    assert "cross_repo_edges=42" in err


def test_cmd_daemon_uninstall_proceeds_with_confirm_when_state_exists(
    monkeypatch: Any, tmp_path: Path
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "workgraph.__main__.inspect_data_dir",
        lambda _d: _fake_data_dir_health(
            tmp_path, repo_group_count=1, cross_repo_edge_count=42
        ),
    )
    monkeypatch.setattr(
        "workgraph.__main__.uninstall_daemon",
        lambda **kwargs: (calls.append(kwargs), (True, []))[1],
    )

    cfg = tmp_path / "config.toml"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{tmp_path / "data"}"\n')
    rc = main(["daemon", "uninstall", "--confirm", "--config", str(cfg)])

    assert rc == 0
    assert len(calls) == 1


def test_cmd_daemon_uninstall_proceeds_without_confirm_when_empty(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """The common case (empty/scratch data_dir) stays zero-friction — no
    --confirm required, matching today's behavior."""
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "workgraph.__main__.inspect_data_dir",
        lambda _d: _fake_data_dir_health(tmp_path),
    )
    monkeypatch.setattr(
        "workgraph.__main__.uninstall_daemon",
        lambda **kwargs: (calls.append(kwargs), (True, []))[1],
    )

    rc = main(["daemon", "uninstall"])

    assert rc == 0
    assert len(calls) == 1


# --- Top-level convenience aliases (`workgraph <verb>`) ---------------------
#
# Each pair below proves the top-level alias and `daemon <verb>` dispatch to
# the exact same underlying function (identical stdout + exit code + side
# effects given identical arguments), not a re-implementation that could
# silently drift. See _DAEMON_DISPATCH / _run_daemon_cmd in __main__.py.


def test_cmd_install_top_level_matches_nested(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    written: list[bool] = []

    def fake_provision(
        _config: object | None = None, **_kw: object
    ) -> tuple[object, Path]:
        return object(), tmp_path / "c.toml"

    def fake_install(_config: object, **kwargs: object) -> Path:
        written.append(bool(kwargs.get("load")))
        return tmp_path / "com.workgraph.watch.plist"

    monkeypatch.setattr("workgraph.__main__.provision_daemon_config", fake_provision)
    monkeypatch.setattr("workgraph.__main__.install_launch_agent", fake_install)

    rc_top = main(["install"])
    out_top = capsys.readouterr().out
    rc_nested = main(["daemon", "install"])
    out_nested = capsys.readouterr().out

    assert rc_top == rc_nested == 0
    assert out_top == out_nested
    assert "workgraph start" in out_top
    assert "workgraph daemon start" in out_top
    assert written == [False, False]


def test_cmd_start_top_level_matches_nested(monkeypatch: Any, capsys: Any) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        "workgraph.__main__.start_daemon", lambda **_k: calls.append("start")
    )

    rc_top = main(["start"])
    out_top = capsys.readouterr().out
    rc_nested = main(["daemon", "start"])
    out_nested = capsys.readouterr().out

    assert rc_top == rc_nested == 0
    assert out_top == out_nested == "started\n"
    assert calls == ["start", "start"]


def test_cmd_stop_top_level_matches_nested(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    calls: list[Path] = []
    cfg = tmp_path / "c.toml"
    data = tmp_path / "data"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    monkeypatch.setattr(
        "workgraph.__main__.stop_daemon",
        lambda data_dir, **_k: calls.append(data_dir),
    )

    rc_top = main(["stop", "--config", str(cfg)])
    out_top = capsys.readouterr().out
    rc_nested = main(["daemon", "stop", "--config", str(cfg)])
    out_nested = capsys.readouterr().out

    assert rc_top == rc_nested == 0
    assert out_top == out_nested == "stopped\n"
    assert calls == [data.resolve(), data.resolve()]


def test_cmd_status_top_level_matches_nested(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    config = tmp_path / "c.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")

    def _status(state: DaemonState, responsive: bool = False) -> DaemonStatus:
        return DaemonStatus(
            state=state,
            data_dir=tmp_path,
            lock_path=tmp_path / "watch.lock",
            socket_path=tmp_path / "ipc.sock",
            pid=1 if state != DaemonState.NOT_RUNNING else None,
            responsive=responsive,
            detail="test",
        )

    monkeypatch.setattr(
        "workgraph.__main__.probe_status",
        lambda _d, **_kw: _status(DaemonState.RUNNING, responsive=True),
    )

    rc_top = main(["status", "--config", str(config)])
    out_top = capsys.readouterr().out
    rc_nested = main(["daemon", "status", "--config", str(config)])
    out_nested = capsys.readouterr().out

    assert rc_top == rc_nested == 0
    assert out_top == out_nested
    assert "state=running" in out_top


def test_cmd_uninstall_top_level_matches_nested(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setenv("WORKGRAPH_LAUNCH_AGENT_LABEL", "com.workgraph.watch.test-eq")
    monkeypatch.setattr(
        "workgraph.__main__.inspect_data_dir",
        lambda _d: _fake_data_dir_health(tmp_path),
    )
    monkeypatch.setattr(
        "workgraph.__main__.uninstall_daemon",
        lambda **kwargs: (calls.append(kwargs), (True, []))[1],
    )

    rc_top = main(["uninstall"])
    out_top = capsys.readouterr().out
    rc_nested = main(["daemon", "uninstall"])
    out_nested = capsys.readouterr().out

    assert rc_top == rc_nested == 0
    assert out_top == out_nested
    assert len(calls) == 2
    # `platform` is a freshly constructed get_platform() object each call
    # (not `==`-comparable); compare the arguments that matter for behavior.
    assert calls[0]["unload"] == calls[1]["unload"]
    assert calls[0]["config_path"] == calls[1]["config_path"]
    assert calls[0]["label"] == calls[1]["label"] == "com.workgraph.watch.test-eq"


def test_cmd_uninstall_top_level_refuses_without_confirm_matches_nested(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    """R25: the shared `_DAEMON_VERBS`/`_DAEMON_DISPATCH` design means the
    refusal-without-`--confirm` behavior can't drift between the top-level
    `uninstall` alias and `daemon uninstall` — prove it, don't assume it."""
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "workgraph.__main__.inspect_data_dir",
        lambda _d: _fake_data_dir_health(
            tmp_path, repo_group_count=2, cross_repo_edge_count=9
        ),
    )
    monkeypatch.setattr(
        "workgraph.__main__.uninstall_daemon",
        lambda **kwargs: (calls.append(kwargs), (True, []))[1],
    )

    rc_top = main(["uninstall"])
    err_top = capsys.readouterr().err
    rc_nested = main(["daemon", "uninstall"])
    err_nested = capsys.readouterr().err

    assert rc_top == rc_nested == 1
    assert err_top == err_nested
    assert "repo_groups=2" in err_top
    assert "cross_repo_edges=9" in err_top
    assert calls == []


# --- restart -----------------------------------------------------------


def test_cmd_restart_stops_then_starts(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    """Restart while the daemon is running: stop, then start, in that order."""
    calls: list[str] = []
    cfg = tmp_path / "c.toml"
    data = tmp_path / "data"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")

    def fake_stop(data_dir: Path, **_k: object) -> None:
        assert data_dir == data.resolve()
        calls.append("stop")

    def fake_start(**_k: object) -> None:
        calls.append("start")

    monkeypatch.setattr("workgraph.__main__.stop_daemon", fake_stop)
    monkeypatch.setattr("workgraph.__main__.start_daemon", fake_start)

    assert main(["restart", "--config", str(cfg)]) == 0
    assert calls == ["stop", "start"]
    assert capsys.readouterr().out == "restarted\n"


def test_cmd_restart_when_not_running_still_succeeds(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    """Restart while nothing is running: `stop_daemon` is already idempotent
    for the not-running case (see its docstring in daemon.py), so restart
    does not special-case it — same "restarted" message and exit 0 as when
    something was actually running (see _cmd_daemon_restart's docstring)."""
    calls: list[str] = []
    cfg = tmp_path / "c.toml"
    data = tmp_path / "data"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")

    def fake_stop_noop(_data_dir: Path, **_k: object) -> None:
        # Simulates stop_daemon's real not-running no-op: returns cleanly.
        calls.append("stop-noop")

    def fake_start(**_k: object) -> None:
        calls.append("start")

    monkeypatch.setattr("workgraph.__main__.stop_daemon", fake_stop_noop)
    monkeypatch.setattr("workgraph.__main__.start_daemon", fake_start)

    assert main(["daemon", "restart", "--config", str(cfg)]) == 0
    assert calls == ["stop-noop", "start"]
    assert capsys.readouterr().out == "restarted\n"


def test_cmd_restart_propagates_start_failure(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    cfg = tmp_path / "c.toml"
    data = tmp_path / "data"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    monkeypatch.setattr("workgraph.__main__.stop_daemon", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "workgraph.__main__.start_daemon",
        lambda **_k: (_ for _ in ()).throw(RuntimeError("LaunchAgent not installed")),
    )
    assert main(["restart", "--config", str(cfg)]) == 1
    assert "LaunchAgent not installed" in capsys.readouterr().err


def test_cmd_restart_top_level_matches_nested(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    calls: list[str] = []
    cfg = tmp_path / "c.toml"
    data = tmp_path / "data"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    monkeypatch.setattr(
        "workgraph.__main__.stop_daemon", lambda *_a, **_k: calls.append("stop")
    )
    monkeypatch.setattr(
        "workgraph.__main__.start_daemon", lambda **_k: calls.append("start")
    )

    rc_top = main(["restart", "--config", str(cfg)])
    out_top = capsys.readouterr().out
    rc_nested = main(["daemon", "restart", "--config", str(cfg)])
    out_nested = capsys.readouterr().out

    assert rc_top == rc_nested == 0
    assert out_top == out_nested == "restarted\n"
    assert calls == ["stop", "start", "stop", "start"]
