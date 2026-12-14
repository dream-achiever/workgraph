# SPDX-License-Identifier: Apache-2.0
"""Each package imports on its own, first, in a fresh interpreter: a cycle
(workgraph.scheduler -> discovery -> scheduler) once broke
``import workgraph.scheduler`` and ``pytest tests/test_scheduler.py``."""

from __future__ import annotations

import subprocess
import sys

import pytest


@pytest.mark.parametrize("module", ["workgraph.scheduler", "workgraph.discovery"])
def test_imports_first_in_a_fresh_interpreter(module: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-500:]
