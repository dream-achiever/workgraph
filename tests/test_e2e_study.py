# SPDX-License-Identifier: Apache-2.0
"""Smoke test (ADR-0104): today's study pack with a frozen clock, a fake
index and a fake local model: the writer builds it, ``study gate`` passes
it, the scheduled ``study`` job meets its contract (the due day has its
pack) and the feature's ``complete`` check says whole."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

import e2e_hub
from test_study_gate_seven_days import GateChat, _fake_index_and_browser  # noqa: F401
from workgraph import clock
from workgraph.agents.study import complete as study_complete
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import models, runner
from workgraph.agents.study.cli import study_job

pytestmark = pytest.mark.e2e
NOW = dt.datetime(2026, 12, 15, 19, 0).astimezone()  # Tuesday, hours closed


def test_study_pack_gate_job_and_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = e2e_hub.make_hub(tmp_path, monkeypatch)
    monkeypatch.setattr(clock, "now", lambda at=None: at or NOW)
    notes = tmp_path / "notes"
    notes.mkdir()
    cfg = cfgmod.StudyConfig(
        roles=["backend-senior"],
        questions=3,
        notes_paths=[str(notes)],
        notes_commit=False,
        refs_online=False,
    )
    cfgmod.save(paths, cfg)
    concept = "Consistent hashing and virtual nodes"
    roles = models.Roles("w", "r", "", judge="j", judge_proven=True, rounds=1)
    runner.generate(
        paths,
        cfg,
        roles,
        GateChat(concept),
        None,
        NOW.replace(tzinfo=None),
        lambda m: None,
        force=True,
        concept=concept,
        day=NOW.date(),
    )
    rc, out = e2e_hub.cli("agents", "study", "gate")
    assert rc == 0 and "1 of 7 passing days in a row" in out, out
    job = study_job(cfg)
    log: list[str] = []
    rep = e2e_hub.run_job(paths, job, NOW.replace(tzinfo=None), log)
    assert rep.status == "ok", (rep.summary(), rep.contract, log)
    assert e2e_hub.broken(paths, job, NOW) == []
    v = study_complete.verdict(paths, NOW)
    assert v.state == "complete", v.why


def test_study_tick_that_writes_no_pack_is_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tick only starts the background writer: a tick that exits 0 while
    the due day (by pack folder name) has no pack is ``incomplete``, never
    ``ok``, and the break names the day and the file it looked for."""
    import dataclasses

    from workgraph.agents.schedule import runner as sched

    paths = e2e_hub.make_hub(tmp_path, monkeypatch)
    (paths.agents_dir / "study" / "packs").mkdir(parents=True)
    # a pack for another day must not count for the due one
    other = paths.agents_dir / "study" / "packs" / "2026-12-14-some-concept"
    other.mkdir()
    (other / "pack.json").write_text("{}")
    (other / "study.pdf").write_bytes(b"%PDF")
    ran: list[list[str]] = []

    def tick(argv: list[str], timeout: int, logf: Path, **kw: object) -> Any:
        ran.append(argv)  # the tick "started a writer" and returned at once
        return sched.StepResult(argv, 0, 0.1, "")

    env = dataclasses.replace(e2e_hub.in_process_env(lambda: NOW), step=tick)
    job = study_job(cfgmod.StudyConfig())
    rep = sched.run_job(paths, job, env=env, force=True, reason="e2e")
    assert ran and ran[0][:4] == ["workgraph", "agents", "study", "tick"]
    assert rep.status == "incomplete", rep.summary()
    assert rep.contract == [
        {
            "path": "~/.agents/study",
            "cause": "output-invalid",
            "why": "no pack for 2026-12-15 (packs/2026-12-15-*/pack.json)",
        }
    ]
