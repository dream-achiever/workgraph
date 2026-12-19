# SPDX-License-Identifier: Apache-2.0
"""Smoke test (ADR-0104): the pending-work brief, through its CLI and as the
scheduled ``brief`` job, holds every section it promises (contract +
complete)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import e2e_hub
from workgraph import clock
from workgraph.agents.brief import complete as brief_complete
from workgraph.agents.brief import macos
from workgraph.agents.schedule.model import builtin_job

pytestmark = pytest.mark.e2e


def test_brief_cli_and_job_leave_every_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = e2e_hub.make_hub(tmp_path, monkeypatch)
    repo = tmp_path / "demo"
    repo.mkdir()
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo)]
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(
            [*git, *args],
            check=True,
            capture_output=True,
            env={"GIT_CONFIG_GLOBAL": "/dev/null", "PATH": "/usr/bin:/bin"},
        )
    (paths.agents_dir / "brief.json").write_text(
        json.dumps(
            {
                "repos": [{"path": str(repo)}],
                "slots": [
                    {"name": "all-day", "days": "daily", "from": "00:00", "to": "23:59"}
                ],
                "notify": False,
            }
        )
    )
    monkeypatch.setattr(macos, "wait_for_user", lambda idle, wait: True)
    rc, out = e2e_hub.cli("agents", "brief", "run", "--no-model")
    assert rc == 0 and "brief written" in out, out
    job = builtin_job("brief")
    now = clock.local()
    log: list[str] = []
    rep = e2e_hub.run_job(paths, job, now, log)
    assert rep.status == "ok", (rep.summary(), log)
    assert e2e_hub.broken(paths, job, now) == []
    v = brief_complete.verdict(paths, now)
    assert v.state == "complete", (v.why, log)
