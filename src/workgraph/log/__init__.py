# SPDX-License-Identifier: Apache-2.0
"""Logging setup for workgraph (stdlib ``logging``)."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import TextIO

from workgraph.config import LoggingConfig

_CONFIGURED = False


class JsonFormatter(logging.Formatter):
    """Minimal JSON log line formatter."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(
    config: LoggingConfig,
    *,
    stream: TextIO | None = None,
    force: bool = False,
) -> None:
    """Configure the root logger once (unless ``force``).

    Idempotent for daemon lifetime. Tests may pass ``force=True``.
    """
    global _CONFIGURED
    if _CONFIGURED and not force:
        return

    level = getattr(logging, config.level.upper(), None)
    if not isinstance(level, int):
        raise ValueError(f"Unknown log level: {config.level!r}")

    handler = logging.StreamHandler(stream or sys.stderr)
    if config.json:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a named logger under the ``workgraph`` hierarchy."""
    if not name.startswith("workgraph"):
        name = f"workgraph.{name}"
    return logging.getLogger(name)


def reset_logging_state() -> None:
    """Test helper: allow ``configure_logging`` to run again."""
    global _CONFIGURED
    _CONFIGURED = False
    root = logging.getLogger()
    root.handlers.clear()
