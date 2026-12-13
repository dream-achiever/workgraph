# SPDX-License-Identifier: Apache-2.0
"""agents schedule: model jobs on battery (models.json battery=normal), the
"turn on VPN" ask, and the metrics job in the model hours."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import conditions, runner
from workgraph.agents.schedule.model import Job, Step, due_reason, load_jobs, load_state

T0 = dt.datetime(2026, 11, 17, 10, 0)  # a Tuesday
ROUTES = "default 192.168.1.1 UGScg en0\n"
HOST = "host:db.internal.example:3306"


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def _battery(paths: HubPaths, mode: str) -> None:
    (paths.agents_dir / "models.json").write_text(json.dumps({"battery": mode}))


def _env(
    now: list[dt.datetime],
    *,
    ac: bool = True,
    low_power: bool = False,
    tcp: str = "",
    routes: str = ROUTES,
    office: bool = True,
) -> tuple[runner.Env, list[list[str]], list[tuple[str, str]]]:
    calls: list[list[str]] = []
    notes: list[tuple[str, str]] = []

    def step(argv: list[str], timeout: int, log: Path) -> runner.StepResult:
        calls.append(argv)
        return runner.StepResult(argv, 0, 0.1)

    env = runner.Env(
        probes=conditions.Probes(
            routes=lambda: routes,
            tcp=lambda h, p: tcp,
            command=lambda argv: 0,
            power=lambda: (ac, low_power),
            idle=lambda: 600.0,
        ),
        step=step,
        now=lambda: now[0],
        sleep=lambda s: None,
        notify=lambda t, m: notes.append((t, m)) or True,
        boot_time=lambda: "boot-1",
        net_fingerprint=lambda: "net-1",
        office_open=lambda p, n: office,
    )
    return env, calls, notes


def _job(models: bool = True, requires: list[str] | None = None) -> Job:
    return Job(
        "j",
        [Step(["true"])],
        at=["10:00"],
        requires=requires if requires is not None else ["ac-power"],
        models=models,
        notify="never",
    )


# ---- battery ---------------------------------------------------------------------
@pytest.mark.parametrize("mode", [None, "small", "off"])
def test_model_job_still_waits_for_mains_by_default(
    paths: HubPaths, mode: str | None
) -> None:
    if mode:
        _battery(paths, mode)
    env, calls, _ = _env([T0], ac=False)
    r = runner.run_job(paths, _job(), env=env)
    assert r.status == "deferred" and r.deferred == ["ac-power: on battery"]
    assert calls == []


def test_model_job_runs_on_battery_when_battery_normal(paths: HubPaths) -> None:
    _battery(paths, "normal")
    env, calls, _ = _env([T0], ac=False)
    r = runner.run_job(paths, _job(), env=env)
    assert r.status == "ok" and calls == [["true"]]


def test_low_power_mode_still_holds_a_model_job_on_battery(paths: HubPaths) -> None:
    _battery(paths, "normal")
    env, calls, _ = _env([T0], ac=False, low_power=True)
    r = runner.run_job(paths, _job(), env=env)
    assert r.status == "deferred" and r.deferred == ["not-low-power: low power mode"]
    assert calls == []


def test_non_model_job_keeps_ac_power(paths: HubPaths) -> None:
    _battery(paths, "normal")
    env, calls, _ = _env([T0], ac=False)
    r = runner.run_job(paths, _job(models=False), env=env)
    assert r.status == "deferred" and calls == []


def test_requires_for_keeps_other_requirements(paths: HubPaths) -> None:
    _battery(paths, "normal")
    job = _job(requires=["network", "ac-power", "not-low-power"])
    assert runner.requires_for(paths, job) == ["network", "not-low-power"]
    _battery(paths, "small")
    assert runner.requires_for(paths, job) == job.requires


def test_broken_models_json_keeps_waiting_for_mains(paths: HubPaths) -> None:
    (paths.agents_dir / "models.json").write_text("{not json")
    assert runner.requires_for(paths, _job()) == ["ac-power"]


# ---- VPN ask ---------------------------------------------------------------------
def test_unreachable_host_with_network_up_asks_for_vpn_once_an_hour(
    paths: HubPaths,
) -> None:
    now = [T0]
    env, calls, notes = _env(now, tcp="unreachable")
    job = _job(models=False, requires=[HOST])
    assert runner.run_job(paths, job, env=env).status == "deferred"
    assert len(notes) == 1 and "VPN" in notes[0][0]
    assert "db.internal.example" in notes[0][1]
    now[0] = T0 + dt.timedelta(minutes=30)
    runner.run_job(paths, job, env=env)
    assert len(notes) == 1  # throttled
    now[0] = T0 + dt.timedelta(minutes=61)
    runner.run_job(paths, job, env=env)
    assert len(notes) == 2
    assert load_state(paths)["vpn_ask"]["job"] == "j"
    assert calls == []


def test_dns_failure_asks_for_vpn(paths: HubPaths) -> None:
    env, _, notes = _env([T0], tcp="dns")
    runner.run_job(paths, _job(models=False, requires=[HOST]), env=env)
    assert len(notes) == 1


@pytest.mark.parametrize(
    "kw",
    [
        {"office": False},  # outside the model hours / a day off
        {"routes": "Internet:\n127 127.0.0.1 UCS lo0\n"},  # no network at all
        {"tcp": ""},  # host reachable: the job runs
    ],
)
def test_no_vpn_ask(paths: HubPaths, kw: dict[str, object]) -> None:
    env, _, notes = _env([T0], tcp=kw.pop("tcp", "unreachable"), **kw)  # type: ignore[arg-type]
    runner.run_job(paths, _job(models=False, requires=[HOST]), env=env)
    assert notes == []


def test_no_vpn_ask_when_network_requirement_fails(paths: HubPaths) -> None:
    env, _, notes = _env(
        [T0], tcp="unreachable", routes="Internet:\n127 127.0.0.1 UCS lo0\n"
    )
    job = _job(models=False, requires=["network", HOST])
    runner.run_job(paths, job, env=env)
    assert notes == []


def test_vpn_hosts_parses_blockers() -> None:
    assert runner.vpn_hosts(
        [
            "host:a.example:443: a.example:443: unreachable",
            "host:b.example: b.example: dns",
            "ac-power: on battery",
        ]
    ) == ["a.example", "b.example"]


# ---- metrics job in the model hours ----------------------------------------------
def test_metrics_job_waits_for_model_hours_and_takes_at(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.__main__ import build_parser
    from workgraph.agents.improve import cli
    from workgraph.agents.improve.cli_metrics import AT, JOB, metrics_job

    job = metrics_job()
    assert job.models and job.at == [AT]
    assert (
        due_reason(job, {}, T0.replace(hour=18, minute=50), set(), False, False) == ""
    )

    def run(*argv: str) -> str:
        args = build_parser().parse_args(["agents", "improve", *argv])
        assert cli.cmd_improve(args, paths) == 0
        return capsys.readouterr().out

    assert "15:30" in run("schedule", "install", "--at", "15:30")
    assert load_jobs(paths)[JOB].at == ["15:30"]
    assert load_jobs(paths)[JOB].models
    run("schedule", "install")  # a reinstall keeps the chosen time
    assert load_jobs(paths)[JOB].at == ["15:30"]
