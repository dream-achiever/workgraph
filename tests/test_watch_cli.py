# SPDX-License-Identifier: Apache-2.0
"""CLI tests for ``workgraph watch`` and ``workgraph daemon``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workgraph.__main__ import main
from workgraph.daemon import DaemonState, DaemonStatus
from workgraph.instance import InstanceConflictError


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
    in `test_daemon_status.py`)."""
    calls: list[dict[str, object]] = []
    monkeypatch.setenv("WORKGRAPH_LAUNCH_AGENT_LABEL", "com.workgraph.watch.test-x")
    monkeypatch.setattr(
        "workgraph.__main__.uninstall_daemon",
        lambda **kwargs: (calls.append(kwargs), (True, []))[1],
    )
    assert main(["daemon", "uninstall"]) == 0
    assert len(calls) == 1
    assert calls[0]["label"] == "com.workgraph.watch.test-x"
