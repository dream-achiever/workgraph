# SPDX-License-Identifier: Apache-2.0
"""Tests for platform abstraction."""

from __future__ import annotations

from datetime import UTC

from workgraph.platform import (
    SystemClock,
    WindowsPlatform,
    detect_os,
    get_platform,
)


def test_detect_os() -> None:
    assert detect_os("darwin") == "darwin"
    assert detect_os("linux") == "linux"
    assert detect_os("win32") == "windows"
    assert detect_os("freebsd") == "other"


def test_posix_paths_linux() -> None:
    plat = get_platform("linux", env={"HOME": "/home/u", "XDG_DATA_HOME": "/home/u/.d"})
    paths = plat.default_paths()
    assert paths.data_dir == __import__("pathlib").Path("/home/u/.d/workgraph")


def test_posix_paths_darwin() -> None:
    plat = get_platform("darwin", env={"HOME": "/Users/a"})
    paths = plat.default_paths()
    assert "Application Support" in str(paths.data_dir)


def test_windows_paths() -> None:
    plat = WindowsPlatform(env={"LOCALAPPDATA": "C:/AppData"})
    paths = plat.default_paths()
    assert paths.data_dir.as_posix().endswith("workgraph/data")


def test_system_clock_aware() -> None:
    now = SystemClock().now()
    assert now.tzinfo == UTC
    assert SystemClock().monotonic() >= 0
