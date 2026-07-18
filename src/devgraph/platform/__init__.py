# SPDX-License-Identifier: Apache-2.0
"""Platform abstraction: OS identity, directories, and clock."""

from __future__ import annotations

import os
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

OsName = Literal["darwin", "linux", "windows", "other"]


class Clock(ABC):
    """Time source for schedulers and tests."""

    @abstractmethod
    def now(self) -> datetime:
        """Return current aware UTC datetime."""

    @abstractmethod
    def monotonic(self) -> float:
        """Return a monotonic clock reading in seconds."""


class SystemClock(Clock):
    """Wall and monotonic clocks from the OS."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()


@dataclass(frozen=True, slots=True)
class PlatformPaths:
    """User-scoped application directories."""

    data_dir: Path
    runtime_dir: Path
    log_dir: Path


class Platform(ABC):
    """OS-facing helpers used by the daemon (paths + identity)."""

    @property
    @abstractmethod
    def name(self) -> OsName:
        """Normalized OS name."""

    @abstractmethod
    def default_paths(self) -> PlatformPaths:
        """Default user-scoped directories for workgraph."""


def detect_os(platform: str | None = None) -> OsName:
    """Map :func:`sys.platform` (or override) to :class:`OsName`."""
    value = (platform or sys.platform).lower()
    if value.startswith("darwin"):
        return "darwin"
    if value.startswith("linux"):
        return "linux"
    if value.startswith("win"):
        return "windows"
    return "other"


class PosixPlatform(Platform):
    """macOS / Linux path layout (XDG-style with sensible fallbacks)."""

    def __init__(self, os_name: OsName, env: dict[str, str] | None = None) -> None:
        if os_name not in {"darwin", "linux", "other"}:
            raise ValueError(f"PosixPlatform does not support {os_name}")
        self._os_name = os_name
        self._env = env if env is not None else dict(os.environ)

    @property
    def name(self) -> OsName:
        return self._os_name

    def default_paths(self) -> PlatformPaths:
        home = Path(self._env.get("HOME", str(Path.home())))
        if self._os_name == "darwin":
            data = home / "Library" / "Application Support" / "workgraph"
            runtime = (
                Path(self._env["XDG_RUNTIME_DIR"]) / "workgraph"
                if "XDG_RUNTIME_DIR" in self._env
                else home / "Library" / "Caches" / "workgraph" / "run"
            )
            logs = home / "Library" / "Logs" / "workgraph"
        else:
            xdg_data = self._env.get("XDG_DATA_HOME", str(home / ".local" / "share"))
            xdg_state = self._env.get("XDG_STATE_HOME", str(home / ".local" / "state"))
            data = Path(xdg_data) / "workgraph"
            runtime = (
                Path(self._env["XDG_RUNTIME_DIR"]) / "workgraph"
                if "XDG_RUNTIME_DIR" in self._env
                else Path(xdg_state) / "workgraph" / "run"
            )
            logs = Path(xdg_state) / "workgraph" / "log"
        return PlatformPaths(data_dir=data, runtime_dir=runtime, log_dir=logs)


class WindowsPlatform(Platform):
    """Windows LOCALAPPDATA-based paths."""

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self._env = env if env is not None else dict(os.environ)

    @property
    def name(self) -> OsName:
        return "windows"

    def default_paths(self) -> PlatformPaths:
        base = Path(
            self._env.get(
                "LOCALAPPDATA",
                str(Path.home() / "AppData" / "Local"),
            )
        )
        root = base / "workgraph"
        return PlatformPaths(
            data_dir=root / "data",
            runtime_dir=root / "run",
            log_dir=root / "log",
        )


def get_platform(
    platform: str | None = None,
    env: dict[str, str] | None = None,
) -> Platform:
    """Factory: return the platform adapter for this process."""
    os_name = detect_os(platform)
    if os_name == "windows":
        return WindowsPlatform(env=env)
    return PosixPlatform(os_name, env=env)
