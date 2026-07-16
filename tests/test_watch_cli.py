# SPDX-License-Identifier: Apache-2.0
"""CLI tests for ``devgraph watch`` and ``devgraph daemon``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from devgraph.__main__ import main
from devgraph.daemon import DaemonState, DaemonStatus
from devgraph.instance import InstanceConflictError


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
        "devgraph.__main__.prepare_watch_app",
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

    monkeypatch.setattr("devgraph.__main__.prepare_watch_app", boom)
    config = tmp_path / "c.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")
    assert main(["watch", "--config", str(config)]) == 1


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
        "devgraph.__main__.probe_status",
        lambda _d: _status(DaemonState.NOT_RUNNING),
    )
    assert main(["daemon", "status", "--config", str(config)]) == 3

    monkeypatch.setattr(
        "devgraph.__main__.probe_status",
        lambda _d: _status(DaemonState.STALE),
    )
    assert main(["daemon", "status", "--config", str(config)]) == 4

    monkeypatch.setattr(
        "devgraph.__main__.probe_status",
        lambda _d: _status(DaemonState.RUNNING, responsive=True),
    )
    assert main(["daemon", "status", "--config", str(config)]) == 0

    monkeypatch.setattr(
        "devgraph.__main__.probe_status",
        lambda _d: _status(DaemonState.RUNNING, responsive=False),
    )
    assert main(["daemon", "status", "--config", str(config)]) == 5


def test_cmd_daemon_start_requires_install(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "devgraph.__main__.start_daemon",
        lambda **_k: (_ for _ in ()).throw(RuntimeError("LaunchAgent not installed")),
    )
    assert main(["daemon", "start"]) == 1
