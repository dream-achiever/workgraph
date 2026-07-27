# SPDX-License-Identifier: Apache-2.0
"""Shared subprocess boundary for first-party CLI plugins."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol


class ProcessRunner(Protocol):
    """Injectable subprocess boundary for tests."""

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run ``argv`` and return a completed process (text mode).

        ``cwd`` matters even when ``argv`` already carries an explicit target
        path: some first-party CLIs (Graphify's ``built_at_commit`` stamping)
        derive git context from the invoking process's own working directory,
        not from the path argument (R19).
        """


class SubprocessRunner:
    """Default runner using :func:`subprocess.run`."""

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(argv),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
        )
