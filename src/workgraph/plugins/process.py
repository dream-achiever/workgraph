# SPDX-License-Identifier: Apache-2.0
"""Shared subprocess boundary for first-party CLI plugins."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from typing import Protocol


class ProcessRunner(Protocol):
    """Injectable subprocess boundary for tests."""

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        """Run ``argv`` and return a completed process (text mode)."""


class SubprocessRunner:
    """Default runner using :func:`subprocess.run`."""

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(argv),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
