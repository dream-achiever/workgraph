# SPDX-License-Identifier: Apache-2.0
"""Secret-file permission watch (plan v3 D5, ADR-0068). Temp homes only."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from workgraph.agents import mode_watch
from workgraph.agents.context import HubPaths
from workgraph.agents.doctor import check_secret_modes, check_secrets


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _profile(home: Path, mode: int = 0o644) -> Path:
    folder = home / ".local/share/workgraph/mcp-profiles"
    folder.mkdir(parents=True)
    path = folder / "code.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(mode)
    return path


def _editor(home: Path, mode: int = 0o644) -> Path:
    path = home / "Library/Application Support/Code/User/settings.json"
    path.parent.mkdir(parents=True)
    data = {"sqltools.connections": [{"name": "qa", "password": "hunter2-long-value"}]}
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(mode)
    return path


def test_registered_and_check(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    profile = _profile(tmp_path)
    editor = _editor(tmp_path)
    watched = {w.path for w in mode_watch.registered(paths)}
    assert {profile, editor} <= watched
    issues = {i.path: i for i in mode_watch.check(paths)}
    assert issues[profile].actual == 0o644 and issues[profile].expected == 0o600
    assert editor in issues


def test_user_listed_file_and_tight_file_ok(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    extra = tmp_path / "secrets.env"
    extra.write_text("A=1", encoding="utf-8")
    extra.chmod(0o640)
    (tmp_path / ".agents").mkdir()
    mode_watch.config_path(paths).write_text(
        json.dumps(
            {"enabled": False, "files": [{"path": "secrets.env", "mode": "600"}]}
        )
    )
    _profile(tmp_path, 0o600)
    assert [i.path for i in mode_watch.check(paths)] == [extra]


def test_tick_silent_until_configured(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    profile = _profile(tmp_path)
    sent: list[str] = []
    result = mode_watch.tick(paths, notify=lambda t, m: sent.append(m) or True)
    assert result["configured"] is False and not sent
    assert _mode(profile) == 0o644


def test_tick_on_restores_and_logs(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    profile = _profile(tmp_path)
    mode_watch.set_enabled(paths, True)
    result = mode_watch.tick(paths, notify=lambda t, m: True)
    assert result == {"issues": 1, "restored": 1, "notified": 0}
    assert _mode(profile) == 0o600
    log = mode_watch.log_path(paths).read_text(encoding="utf-8").splitlines()
    row = json.loads(log[-1])
    assert row["action"] == "restored" and row["actual"] == "644"
    assert mode_watch.status(paths)["restores_logged"] == 1


def test_tick_off_notifies_once_and_leaves_file(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    profile = _profile(tmp_path)
    mode_watch.set_enabled(paths, False)
    sent: list[str] = []

    def note(title: str, message: str) -> bool:
        sent.append(message)
        return True

    assert mode_watch.tick(paths, notify=note)["notified"] == 1
    assert mode_watch.tick(paths, notify=note)["notified"] == 0  # once per state
    assert len(sent) == 1 and _mode(profile) == 0o644
    assert mode_watch.review_lines(paths)  # and the hub review lists it
    profile.chmod(0o600)
    mode_watch.tick(paths, notify=note)
    assert not (mode_watch.state_dir(paths) / "notified.json").exists()


def test_tick_never_raises(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    paths = HubPaths(tmp_path)
    mode_watch.set_enabled(paths, True)

    def boom(_paths: HubPaths) -> list[mode_watch.ModeIssue]:
        raise RuntimeError("broken")

    monkeypatch.setattr(mode_watch, "check", boom)
    assert "error" in mode_watch.tick(paths)


def test_daemon_ticker_throttles(tmp_path: Path) -> None:
    calls = []
    ticker = mode_watch.DaemonTicker(HubPaths(tmp_path), every=30)
    calls.append(ticker(now=100.0))
    calls.append(ticker(now=110.0))
    calls.append(ticker(now=131.0))
    assert calls[0] is not None and calls[1] is None and calls[2] is not None


def test_doctor_reports_once_per_file(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    editor = _editor(tmp_path)
    modes = check_secret_modes(paths)
    assert any(str(editor.name) in f.message and "644" in f.message for f in modes)
    # check_secrets no longer repeats the file-mode row for the same file
    assert not any("(file mode)" in f.message for f in check_secrets(paths))
