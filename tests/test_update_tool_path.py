# SPDX-License-Identifier: Apache-2.0
"""Scheduled `workgraph update` must find uv and codegraph under launchd's
minimal PATH (field: every scheduled update failed with "No such file or
directory: 'uv'")."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from workgraph import daemon


def test_ensure_tool_path_adds_tool_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    merged = daemon.ensure_tool_path(tmp_path).split(os.pathsep)
    assert merged[:2] == ["/usr/bin", "/bin"]  # existing order kept first
    assert str(tmp_path / ".local/bin") in merged
    assert "/opt/homebrew/bin" in merged
    assert len(merged) == len(set(merged))  # no duplicates
    assert os.environ["PATH"].split(os.pathsep) == merged


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgent is macOS-only")
def test_update_checker_plist_sets_path(tmp_path: Path) -> None:
    dest = daemon.install_update_checker_launch_agent(
        home=tmp_path, label="com.workgraph.update.unit-test", load=False
    )
    text = dest.read_text(encoding="utf-8")
    assert "<key>EnvironmentVariables</key>" in text
    assert f"{tmp_path}/.local/bin" in text
    assert "/opt/homebrew/bin" in text


def _receipt(home: Path, requirement: str) -> None:
    folder = home / ".local/share/uv/tools/workgraph"
    folder.mkdir(parents=True)
    (folder / "uv-receipt.toml").write_text(f"[tool]\nrequirements = [{requirement}]\n")


def _git(repo: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def test_remote_reinstall_skipped_for_newer_local_checkout(tmp_path: Path) -> None:
    up, repo = tmp_path / "up", tmp_path / "repo"
    up.mkdir()
    _git(up, "init", "-q", "-b", "main")
    (up / "a.txt").write_text("a\n")
    _git(up, "add", "-A")
    _git(up, "commit", "-qm", "a")
    _git(tmp_path, "clone", "-q", str(up), str(repo))
    home = tmp_path / "home"
    _receipt(home, f'{{ name = "workgraph", directory = "{repo}" }}')
    assert daemon.local_install_is_newer(home) is None  # same as upstream
    (repo / "a.txt").write_text("changed\n")
    assert "uncommitted" in (daemon.local_install_is_newer(home) or "")
    _git(repo, "commit", "-qam", "b")
    assert "ahead" in (daemon.local_install_is_newer(home) or "")


def test_remote_install_is_never_skipped(tmp_path: Path) -> None:
    _receipt(tmp_path, '{ name = "workgraph", git = "ssh://git@host/x.git" }')
    assert daemon.local_install_is_newer(tmp_path) is None
    assert daemon.local_install_is_newer(tmp_path / "missing") is None
