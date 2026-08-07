# SPDX-License-Identifier: Apache-2.0
"""Logging setup for workgraph (stdlib ``logging``)."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TextIO

from workgraph.config import LoggingConfig
from workgraph.platform import Platform, get_platform

_CONFIGURED = False

# Background/daemon file sink (ADR-0010, completed 2026-08-07): lives under
# the same platform-appropriate log directory already resolved for the
# LaunchAgent's own raw stdout/stderr capture (``PlatformPaths.log_dir`` —
# see ``daemon.py``'s ``watch.out.log``/``watch.err.log``), a distinct
# filename so this structured sink never collides with that existing,
# unrelated OS-level redirect.
LOG_FILENAME = "watch.jsonl"

# Bounded via stdlib's own RotatingFileHandler rather than a bespoke scheme
# — already part of this module's existing `logging` dependency, no new
# dependency, a few lines. 10MB x 5 backups (50MB ceiling) is a starting
# default, not measured against real daemon log volume.
_LOG_FILE_MAX_BYTES = 10_000_000
_LOG_FILE_BACKUP_COUNT = 5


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


def default_log_file_path(platform: Platform | None = None) -> Path:
    """Background/daemon structured log file: ``<platform log_dir>/watch.jsonl``."""
    plat = platform or get_platform()
    return plat.default_paths().log_dir / LOG_FILENAME


def configure_logging(
    config: LoggingConfig,
    *,
    stream: TextIO | None = None,
    force: bool = False,
    background: bool = False,
    platform: Platform | None = None,
) -> None:
    """Configure the root logger once (unless ``force``).

    Idempotent for daemon lifetime. Tests may pass ``force=True``.

    ``background=True`` (the LaunchAgent daemon path — see ``workgraph
    watch --background``, wired by ``daemon.py``'s ``watch_program_argv``)
    additionally attaches a rotating structured-JSON file sink at
    :func:`default_log_file_path`, on top of — not instead of — the
    existing stderr/stream handler above. The file sink always writes JSON
    via :class:`JsonFormatter` regardless of ``config.json``, which
    continues to govern only the stderr stream's own format, unchanged.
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
    # Close before clearing: a prior `force=True` reconfigure may have
    # attached a RotatingFileHandler (background=True) holding a real open
    # file descriptor. StreamHandler.close() is a no-op on stderr/stdout,
    # so this is safe for the common case too.
    for old_handler in root.handlers:
        old_handler.close()
    root.handlers.clear()
    root.addHandler(handler)

    if background:
        log_path = default_log_file_path(platform)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=_LOG_FILE_MAX_BYTES,
            backupCount=_LOG_FILE_BACKUP_COUNT,
        )
        file_handler.setFormatter(JsonFormatter())
        root.addHandler(file_handler)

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
    for old_handler in root.handlers:
        old_handler.close()
    root.handlers.clear()
