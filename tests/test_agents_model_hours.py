# SPDX-License-Identifier: Apache-2.0
"""Model hours: background model work only in the developer's hours (ADR-0087)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import hours

OFFICE = hours.Hours("09:00", "17:30", ("mon", "tue", "wed", "thu", "fri"))
WED = dt.date(2026, 11, 25)  # a Wednesday


def at(day: dt.date, hhmm: str) -> dt.datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m))


def test_office_hours_open_and_closed() -> None:
    assert OFFICE.open_at(at(WED, "09:00"))
    assert OFFICE.open_at(at(WED, "17:29"))
    assert not OFFICE.open_at(at(WED, "17:30"))
    assert not OFFICE.open_at(at(WED, "08:59"))
    sat = WED + dt.timedelta(days=3)
    assert not OFFICE.open_at(at(sat, "11:00"))
    assert hours.Hours().open_at(at(sat, "03:00"))  # unset: any time


def test_overnight_window_belongs_to_the_day_it_began() -> None:
    night = hours.Hours("22:00", "06:00", ("fri",))
    fri = WED + dt.timedelta(days=2)
    assert night.open_at(at(fri, "23:00"))
    assert night.open_at(at(fri + dt.timedelta(days=1), "05:00"))  # Sat 05:00
    assert not night.open_at(at(WED, "23:00"))


def test_next_open_skips_the_weekend() -> None:
    fri = WED + dt.timedelta(days=2)
    assert OFFICE.next_open(at(fri, "18:00")) == at(fri + dt.timedelta(days=3), "09:00")
    assert OFFICE.next_open(at(WED, "07:00")) == at(WED, "09:00")
    assert OFFICE.next_open(at(WED, "10:00")) == at(WED, "10:00")
    assert OFFICE.label() == "09:00-17:30 mon-fri"


@pytest.mark.parametrize(
    "raw",
    [
        {"from": "9:00", "to": "17:30"},
        {"from": "09:00"},
        {"from": "09:00", "to": "09:00"},
        {"from": "09:00", "to": "17:30", "days": ["funday"]},
    ],
)
def test_bad_hours_are_refused(raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        hours.from_raw(raw)


def test_save_keeps_other_model_settings(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    f = paths.agents_dir / "models.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"battery": "off"}))
    hours.save(paths, OFFICE)
    data = json.loads(f.read_text())
    assert data["battery"] == "off"
    assert hours.load(paths) == OFFICE
    hours.save(paths, hours.Hours())
    assert "hours" not in json.loads(f.read_text())
    f.write_text("{broken")
    assert hours.load_safe(paths).any_time  # a typo never breaks a job


def test_only_background_work_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    hours.save(paths, OFFICE)
    evening = at(WED, "20:00")
    assert hours.allowed(paths, evening)  # the developer typed it
    hours.mark_background()
    assert not hours.allowed(paths, evening)
    assert (
        hours.closed_reason(paths, evening)
    ) == "outside model hours (09:00-17:30 mon-fri; next Thu 09:00)"
    assert hours.allowed(paths, at(WED, "10:00"))


def test_a_run_begun_in_hours_may_finish_within_the_grace(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    hours.save(paths, OFFICE)
    hours.mark_background()
    assert hours.allowed(paths, at(WED, "17:20"))
    assert hours.allowed(paths, at(WED, "17:50"))  # 20 min past close
    assert not hours.allowed(paths, at(WED, "18:10"))


class _FakeRuntime:
    url = "http://127.0.0.1:9"
    label = "fake"
    can_install = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    def installed(self) -> list[dict[str, Any]]:
        self.calls.append("installed")
        return []

    def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        self.calls.append("chat")
        return {"text": "ok"}

    def embed(self, model: str, texts: list[str], timeout: float) -> Any:
        self.calls.append("embed")
        return [[0.0]]


def test_gate_blocks_model_work_but_not_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import backend

    paths = HubPaths(tmp_path)
    hours.save(paths, OFFICE)
    hours.mark_background()
    monkeypatch.setattr(hours, "closed_reason", lambda p, now=None: "outside")
    inner = _FakeRuntime()
    gate = backend.HoursGate(inner, paths)  # type: ignore[arg-type]
    assert gate.installed() == []
    with pytest.raises(backend.OutsideModelHours):
        gate.chat("m", "s", "u", max_tokens=1, num_ctx=1, timeout=1)
    with pytest.raises(backend.ModelRuntimeError):  # callers' existing handling
        gate.embed("m", ["x"], 1)
    assert inner.calls == ["installed"]
    monkeypatch.setattr(hours, "closed_reason", lambda p, now=None: "")
    assert gate.chat("m", "s", "u", max_tokens=1, num_ctx=1, timeout=1)["text"]


def test_make_runtime_gates_only_background(tmp_path: Path) -> None:
    from workgraph.agents.localmodels import backend

    paths = HubPaths(tmp_path)
    assert not isinstance(backend.make_runtime(paths), backend.HoursGate)
    hours.mark_background()
    assert isinstance(backend.make_runtime(paths), backend.HoursGate)


# ---- scheduler ------------------------------------------------------------------
def _job(**kw: Any) -> Any:
    from workgraph.agents.schedule.model import Job, Step

    return Job("evolve", [Step(["true"])], **kw)


def test_models_job_waits_for_the_hours() -> None:
    from workgraph.agents.schedule.model import due_reason

    job = _job(at=["11:00"], on=["wake"], models=True)
    noon = at(WED, "12:00")
    assert due_reason(job, {}, noon, {"wake"}, models_open=False) == ""
    assert due_reason(job, {}, noon, {"wake"}, models_open=True) == "event wake"
    job.models = False  # other jobs are not affected
    assert due_reason(job, {}, noon, {"wake"}, models_open=False) == "event wake"


def test_evening_slot_catches_up_next_morning_once() -> None:
    from workgraph.agents.schedule.model import due_reason

    job = _job(at=["19:30"], models=True, once_per_day_after_success=True)
    thu_9 = at(WED + dt.timedelta(days=1), "09:05")
    before = {"last_attempt": "2026-11-24T19:30:00"}  # Tue run, Wed missed
    assert due_reason(job, before, thu_9, set(), models_open=True) == (
        "slot 19:30 wed (caught up in model hours)"
    )
    after = {"last_attempt": "2026-11-26T09:05:00"}
    assert due_reason(job, after, at(WED + dt.timedelta(days=1), "11:00"), set()) == ""


def test_monday_catches_up_fridays_missed_slot() -> None:
    from workgraph.agents.schedule.model import due_reason

    fri, mon = WED + dt.timedelta(days=2), WED + dt.timedelta(days=5)
    job = _job(at=["19:30"], models=True, days=["mon", "tue", "wed", "thu", "fri"])
    st = {"last_attempt": at(fri, "09:00").isoformat()}
    assert "fri (caught up" in due_reason(job, st, at(mon, "09:00"), set())


def test_dispatch_holds_models_jobs_outside_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.schedule import runner
    from workgraph.agents.schedule.model import save_jobs

    paths = HubPaths(tmp_path)
    hours.save(paths, OFFICE)
    save_jobs(paths, {"evolve": _job(on=["login"], models=True)})
    monkeypatch.setattr(runner, "detect_events", lambda p, e: {"login"})
    ran: list[str] = []

    class Rep:
        def to_json(self) -> dict[str, str]:
            return {"status": "ok"}

    monkeypatch.setattr(
        runner, "run_job", lambda p, job, env, reason: ran.append(reason) or Rep()
    )
    runner.dispatch(paths, env=runner.Env(now=lambda: at(WED, "20:00")))
    assert ran == []
    runner.dispatch(paths, env=runner.Env(now=lambda: at(WED, "10:00")))
    assert ran == ["event login"]


def test_job_steps_run_as_background_unless_typed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from workgraph.agents.schedule import runner

    assert runner._env(tmp_path)[hours.BACKGROUND_ENV] == "1"
    monkeypatch.setenv(hours.BACKGROUND_ENV, "0")  # `schedule run NAME`
    assert runner._env(tmp_path)[hours.BACKGROUND_ENV] == "0"


def test_model_jobs_are_flagged() -> None:
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.career.cli_leads import leads_job
    from workgraph.agents.career.config import CareerConfig
    from workgraph.agents.career.leads.config import LeadsConfig
    from workgraph.agents.evolve.cli import evolve_job
    from workgraph.agents.evolve.config import EvolveConfig

    assert evolve_job(EvolveConfig()).models
    assert career_cli.career_job(CareerConfig()).models
    assert leads_job(LeadsConfig()).models


# ---- study ----------------------------------------------------------------------
def test_study_writes_packs_in_model_hours_when_it_has_no_window(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import config as study_config

    paths = HubPaths(tmp_path)
    assert not study_config.load(paths).preparing()
    hours.save(paths, OFFICE)
    cfg = study_config.load(paths)
    assert (cfg.prepare_from, cfg.prepare_to) == ("09:00", "17:30")
    assert cfg.in_prepare(at(WED, "16:00")) and not cfg.in_prepare(at(WED, "18:00"))
    assert "prepare" not in cfg.to_json()  # follows the hours, not copied
    own = study_config.StudyConfig(prepare_from="10:00", prepare_to="12:00")
    assert study_config._with_model_hours(paths, own).prepare_from == "10:00"


# ---- CLI ------------------------------------------------------------------------
def test_cli_sets_and_shows_hours(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from workgraph.agents.localmodels.cli import cmd_models
    from workgraph.agents.schedule.model import load_jobs, save_jobs
    from workgraph.agents.study.cli import study_job

    paths = HubPaths(tmp_path)
    save_jobs(paths, {"study": study_job()})

    def run(**kw: Any) -> int:
        ns = argparse.Namespace(
            models_command="hours",
            start=None,
            end=None,
            days=None,
            any_time=False,
            json=False,
        )
        for k, v in kw.items():
            setattr(ns, k, v)
        return cmd_models(ns, paths)

    assert run(start="09:00", end="17:30") == 0
    out = capsys.readouterr().out
    assert "model hours: 09:00-17:30 mon-fri" in out
    assert "09:00" in load_jobs(paths)["study"].at  # pack writes follow
    assert run(start="9am") == 2
    assert run(json=True) == 0
    data = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert data["from"] == "09:00" and data["days"][0] == "mon"
    assert run(any_time=True) == 0
    assert "any time" in capsys.readouterr().out
