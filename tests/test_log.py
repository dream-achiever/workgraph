# SPDX-License-Identifier: Apache-2.0
"""Tests for logging setup."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

from workgraph.config import LoggingConfig
from workgraph.log import (
    configure_logging,
    default_log_file_path,
    get_logger,
    reset_logging_state,
)
from workgraph.platform import PosixPlatform


def setup_function() -> None:
    reset_logging_state()


def test_text_logging() -> None:
    stream = io.StringIO()
    configure_logging(LoggingConfig(level="INFO"), stream=stream, force=True)
    get_logger("test").info("hello")
    assert "hello" in stream.getvalue()


def test_json_logging() -> None:
    stream = io.StringIO()
    configure_logging(LoggingConfig(level="INFO", json=True), stream=stream, force=True)
    get_logger("test").info("hello")
    line = stream.getvalue().strip()
    payload = json.loads(line)
    assert payload["message"] == "hello"
    assert payload["level"] == "INFO"


def test_idempotent_without_force() -> None:
    stream_a = io.StringIO()
    stream_b = io.StringIO()
    configure_logging(LoggingConfig(level="INFO"), stream=stream_a, force=True)
    configure_logging(LoggingConfig(level="DEBUG"), stream=stream_b, force=False)
    assert logging.getLogger().level == logging.INFO


def test_default_log_file_path_reuses_platform_log_dir(tmp_path: Path) -> None:
    """ADR-0010: file sink lives under the same platform log_dir the
    LaunchAgent's own stdout/stderr redirect already uses, not a new
    convention."""
    plat = PosixPlatform("darwin", env={"HOME": str(tmp_path / "home")})
    assert default_log_file_path(plat) == plat.default_paths().log_dir / "watch.jsonl"


def test_background_creates_json_file_sink(tmp_path: Path) -> None:
    """Background/daemon runs must produce a discoverable, valid-JSON log file."""
    stream = io.StringIO()
    plat = PosixPlatform("darwin", env={"HOME": str(tmp_path / "home")})
    log_path = default_log_file_path(plat)
    assert not log_path.exists()

    configure_logging(
        LoggingConfig(level="INFO"),
        stream=stream,
        force=True,
        background=True,
        platform=plat,
    )
    get_logger("test").info("hello from background")

    assert log_path.is_file()
    lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["message"] == "hello from background"
    assert payload["level"] == "INFO"
    # The existing stderr/stream sink is unaffected -- this adds a sink,
    # it does not replace it.
    assert "hello from background" in stream.getvalue()


def test_foreground_does_not_create_file_sink(tmp_path: Path) -> None:
    """Ad-hoc foreground runs (background=False, the default) must not
    create any file under the platform log dir."""
    stream = io.StringIO()
    plat = PosixPlatform("darwin", env={"HOME": str(tmp_path / "home")})
    log_path = default_log_file_path(plat)

    configure_logging(
        LoggingConfig(level="INFO"), stream=stream, force=True, platform=plat
    )
    get_logger("test").info("hello from foreground")

    assert not log_path.exists()
    assert "hello from foreground" in stream.getvalue()
