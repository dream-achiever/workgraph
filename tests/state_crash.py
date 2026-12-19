# SPDX-License-Identifier: Apache-2.0
"""Helpers for the ADR-0102 caller tests (``tests/test_state_crash_*.py``):
a writer killed mid-write must leave each caller's file as it was. The
``crash`` fixture is in ``conftest.py``."""

from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
from typing import Any

_real_open = io.open


class Killed(OSError):
    pass


class DiesOnWrite:
    def __init__(self, real: Any) -> None:
        self._real = real

    def write(self, data: Any) -> int:
        raise Killed("killed mid-write")

    def __enter__(self) -> DiesOnWrite:
        return self

    def __exit__(self, *exc: object) -> None:
        self._real.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def dying_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
    """``io.open`` whose files opened for writing fail on the first write: the
    point a ``kill -9`` or a job timeout hits an in-place ``write_text`` (the
    file is already truncated). Through ``workgraph.state`` the half-written
    data is a temp file and the real file keeps its old content."""
    real = _real_open(file, mode, *args, **kwargs)
    return DiesOnWrite(real) if set(mode) & set("wax+") else real


def seed(path: Path, text: str) -> None:
    """Write ``text`` with plain ``os`` calls, which ``crash`` leaves alone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


def survives(path: Path, call: Any, old: str = "old content\n") -> None:
    """``path`` holds ``old``; ``call()`` dies mid-write; ``path`` still holds
    ``old`` and no temp file is left beside it."""
    seed(path, old)
    with contextlib.suppress(Killed):
        call()
    assert path.read_text(encoding="utf-8") == old
    assert not [p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")]
