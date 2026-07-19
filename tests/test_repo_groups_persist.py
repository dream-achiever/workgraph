# SPDX-License-Identifier: Apache-2.0
"""Repo groups survive a real process restart (CLI subprocess boundary)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from helpers_discovery import make_git_repo


def _cli(config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "workgraph", *args, "--config", str(config)],
        check=True,
        capture_output=True,
        text=True,
    )


def test_group_survives_process_restart(tmp_path: Path) -> None:
    """Create in process A; list in process B against the same data_dir SQLite.

    Phase 1 exit criterion is daemon/process restart durability — not merely
    reopening a DI container in the same interpreter (see Investigation 008).
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    config = tmp_path / "workgraph.toml"
    config.write_text(f'data_dir = "{data_dir.as_posix()}"\n', encoding="utf-8")

    repo_a = make_git_repo(tmp_path / "svc-a")
    repo_b = make_git_repo(tmp_path / "svc-b")

    created = _cli(config, "repos", "group", "create", "campaign")
    assert "created group campaign" in created.stdout
    group_id = created.stdout.strip().split("(")[-1].rstrip(")")

    _cli(
        config,
        "repos",
        "group",
        "add",
        "campaign",
        str(repo_a.path),
        str(repo_b.path),
    )

    # New OS process — simulates daemon restart / fresh CLI invocation.
    listed = _cli(config, "repos", "group", "list")
    assert f"campaign\t{group_id}\tmembers=2" in listed.stdout
    assert str(repo_a.path.resolve()) in listed.stdout
    assert str(repo_b.path.resolve()) in listed.stdout
