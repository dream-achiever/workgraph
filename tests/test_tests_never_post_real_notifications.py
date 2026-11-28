# SPDX-License-Identifier: Apache-2.0
"""The suite-wide guard (conftest) keeps tests off the developer's Mac."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import lockscreen, wallpaper


def _fail(*a: object, **k: object) -> None:
    pytest.fail(f"a real process was started: {a!r}")


def test_study_notification_never_starts_a_real_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", _fail)
    monkeypatch.setattr(sys, "platform", "darwin")
    paths = HubPaths(tmp_path)
    post = lockscreen.default_post(paths, respect_quiet=False)
    assert post([("Concept of the day: Consistent hashing", "3 questions")], []) == 1


def test_wallpaper_calls_never_start_a_real_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", _fail)
    monkeypatch.setattr(sys, "platform", "darwin")
    wallpaper.show(tmp_path / "card.png")
    assert wallpaper.current() == []


def test_a_test_can_still_pass_its_own_runner(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    wallpaper.show(tmp_path / "card.png", run=run)
    assert seen and seen[0][:3] == [
        sys.executable,
        "-m",
        "workgraph.agents.study.wallpaper_native",
    ]
    assert seen[0][3] == "set"
