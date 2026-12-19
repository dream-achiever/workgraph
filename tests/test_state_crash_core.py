# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: core files (.graphifyignore) survive a writer killed mid-write."""

from __future__ import annotations

from pathlib import Path

from state_crash import survives


def test_graphifyignore_survives_a_kill(tmp_path: Path, crash: None) -> None:
    from workgraph import index_health

    survives(
        tmp_path / ".graphifyignore",
        lambda: index_health.write_ignores(tmp_path, ["build/"]),
    )
