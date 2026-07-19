# SPDX-License-Identifier: Apache-2.0
"""Shared pytest skips for optional provider CLIs (codegraph / graphify).

Canonical guard for tests that enable real plugins or call
``CodeGraphPlugin.create`` / ``GraphifyPlugin.create`` without a fake binary.
Import these markers instead of inlining ``shutil.which`` skipifs — that pattern
was duplicated nine times and still missed a tenth (Phase 6 follow-up).
"""

from __future__ import annotations

import shutil

import pytest

requires_codegraph = pytest.mark.skipif(
    shutil.which("codegraph") is None,
    reason="codegraph CLI not installed",
)

requires_graphify = pytest.mark.skipif(
    shutil.which("graphify") is None,
    reason="graphify CLI not installed",
)

requires_codegraph_and_graphify = pytest.mark.skipif(
    shutil.which("codegraph") is None or shutil.which("graphify") is None,
    reason="codegraph and graphify CLIs both required",
)
