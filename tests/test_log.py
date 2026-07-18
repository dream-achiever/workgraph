# SPDX-License-Identifier: Apache-2.0
"""Tests for logging setup."""

from __future__ import annotations

import io
import json
import logging

from workgraph.config import LoggingConfig
from workgraph.log import configure_logging, get_logger, reset_logging_state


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
