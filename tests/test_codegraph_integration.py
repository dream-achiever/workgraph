# SPDX-License-Identifier: Apache-2.0
"""Optional integration test: real ``codegraph`` init + sync.

Skipped when the ``codegraph`` binary is not on PATH so CI stays green
without the tool installed.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from workgraph.plugins.codegraph import CODEGRAPH_INDEX_DIR, CodeGraphPlugin

pytestmark = pytest.mark.skipif(
    shutil.which("codegraph") is None,
    reason="codegraph CLI not installed",
)


def test_real_init_then_sync(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "hello.py").write_text(
        "def hello() -> int:\n    return 1\n",
        encoding="utf-8",
    )

    plugin = CodeGraphPlugin.create(timeout_seconds=120.0)
    assert CodeGraphPlugin.has_index(repo) is False

    init_result = plugin.ensure_indexed(repo)
    assert init_result.ok is True, init_result.error or init_result.stderr
    assert init_result.operation == "init_repo"
    assert (repo / CODEGRAPH_INDEX_DIR).is_dir()

    sync_result = plugin.ensure_indexed(repo)
    assert sync_result.ok is True, sync_result.error or sync_result.stderr
    assert sync_result.operation == "sync_repo"
