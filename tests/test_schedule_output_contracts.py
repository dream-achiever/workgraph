# SPDX-License-Identifier: Apache-2.0
"""Output contracts (ADR-0104): a successful run whose declared output is
missing, stale, empty or not JSON becomes ``incomplete``; plain-string
``writes`` still mean "exists"; an old schedule.json loads unchanged; every
job workgraph offers has a contract."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import cli as schedule_cli
from workgraph.agents.schedule import conditions, contract, contracts, runner
from workgraph.agents.schedule.model import (
    BUILTINS,
    Job,
    Step,
    builtin_job,
    load_jobs,
    load_state,
    save_jobs,
    schedule_file,
)

T0 = dt.datetime(2026, 11, 17, 9, 5)  # a Tuesday


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def _env(writes: dict[Path, str] | None = None, rc: int = 0) -> runner.Env:
    """A runner env whose one step writes ``writes`` and exits ``rc``."""

    def step(argv: list[str], timeout: int, log: Path) -> runner.StepResult:
        for p, text in (writes or {}).items():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return runner.StepResult(argv, rc, 0.1, "boom" if rc else "")

    return runner.Env(
        probes=conditions.Probes(
            routes=lambda: "default 1.1.1.1 UGScg en0\n",
            tcp=lambda h, p: "",
            command=lambda a: 0,
            power=lambda: (True, False),
            idle=lambda: 600.0,
        ),
        step=step,
        now=lambda: T0,
        sleep=lambda s: None,
        notify=lambda t, m: True,
        advise=lambda p, j, t: "",
        repair=lambda argv: 0,
        boot_time=lambda: "boot-1",
        net_fingerprint=lambda: "net-1",
    )


def _job(writes: list[str | dict[str, object]]) -> Job:
    return Job("mine", [Step(["mytool", "go"])], every_minutes=60, writes=writes)


def _age(p: Path, hours: float) -> None:
    t = (T0 - dt.timedelta(hours=hours)).timestamp()
    os.utime(p, (t, t))


def _history(paths: HubPaths) -> list[dict[str, object]]:
    text = runner.history_file(paths).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


# ---- contract parsing ---------------------------------------------------------------
def test_plain_string_is_an_exists_contract_and_round_trips() -> None:
    out = contract.Output.parse("~/x.md")
    assert out.plain and out.to_json() == "~/x.md"
    full = {"path": "~/y.json", "fresh_within": "26h", "min_bytes": 1, "json": True}
    assert contract.Output.parse(full).to_json() == full


@pytest.mark.parametrize(
    "bad, msg",
    [
        ({"path": "~/x", "fresh_within": "soon"}, "fresh_within"),
        ({"path": "~/x", "colour": "red"}, "unknown key"),
        ({"fresh_within": "1h"}, "needs a path"),
        ({"path": "~/x", "check": "nomodule"}, "module:func"),
        ({"path": "~/x", "min_bytes": -1}, "negative"),
        ("  ", "empty path"),
        (3, "neither"),
    ],
)
def test_bad_contracts_are_refused(bad: object, msg: str) -> None:
    with pytest.raises(ValueError, match=msg):
        contract.Output.parse(bad)  # type: ignore[arg-type]


def test_job_validate_refuses_a_bad_contract() -> None:
    with pytest.raises(ValueError, match="job mine: fresh_within"):
        _job([{"path": "~/x", "fresh_within": "26x"}]).validate()


def test_window_units() -> None:
    assert contract.window("90m") == dt.timedelta(minutes=90)
    assert contract.window("26h") == dt.timedelta(hours=26)
    assert contract.window("8d") == dt.timedelta(days=8)


# ---- contract checking --------------------------------------------------------------
def test_verify_names_each_broken_output(tmp_path: Path) -> None:
    (tmp_path / "old.md").write_text("x")
    _age(tmp_path / "old.md", 30)
    (tmp_path / "empty.md").write_text("")
    (tmp_path / "bad.json").write_text("{not json")
    (tmp_path / "good.json").write_text('{"a": 1}')
    outs = contract.parse_all(
        [
            "~/missing.md",
            {"path": "~/old.md", "fresh_within": "26h"},
            {"path": "~/empty.md", "min_bytes": 1},
            {"path": "~/bad.json", "json": True},
            {"path": "~/good.json", "json": True, "fresh_within": "1h"},
        ]
    )
    got = contract.verify(outs, T0, home=tmp_path)
    assert [(b.path, b.cause) for b in got] == [
        ("~/missing.md", contract.MISSING),
        ("~/old.md", contract.STALE),
        ("~/empty.md", contract.INVALID),
        ("~/bad.json", contract.INVALID),
    ]
    assert "30h ago" in got[1].why and "wants within 26h" in got[1].why


def test_a_folder_is_fresh_by_its_newest_entry(tmp_path: Path) -> None:
    folder = tmp_path / "out"
    folder.mkdir()
    (folder / "a").write_text("1")
    _age(folder / "a", 50)
    _age(folder, 50)
    out = contract.Output.parse({"path": "~/out", "fresh_within": "26h"})
    assert contract.verify_one(out, T0, home=tmp_path) is not None
    (folder / "b").write_text("2")
    _age(folder / "b", 1)
    _age(folder, 50)  # the folder's own time stays old
    assert contract.verify_one(out, T0, home=tmp_path) is None


def checker_ok(path: Path, now: dt.datetime) -> str:
    return ""


def checker_says_no(path: Path, now: dt.datetime) -> str:
    return f"{path.name} lacks a section"


def checker_raises(path: Path, now: dt.datetime) -> str:
    raise RuntimeError("checker broke")


def test_a_check_function_decides_and_a_raising_check_is_a_finding(
    tmp_path: Path,
) -> None:
    (tmp_path / "x.md").write_text("x")
    mod = __name__

    def run(fn: str) -> contract.Broken | None:
        out = contract.Output.parse({"path": "~/x.md", "check": f"{mod}:{fn}"})
        return contract.verify_one(out, T0, home=tmp_path)

    assert run("checker_ok") is None
    said = run("checker_says_no")
    assert said is not None and said.why == "x.md lacks a section"
    raised = run("checker_raises")
    assert raised is not None and "RuntimeError: checker broke" in raised.why


# ---- the runner ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "spec, prepare, cause",
    [
        ("~/out.md", None, contract.MISSING),
        ({"path": "~/out.md", "fresh_within": "26h"}, "stale", contract.STALE),
        ({"path": "~/out.md", "min_bytes": 1}, "", contract.INVALID),
        ({"path": "~/out.md", "json": True}, "{oops", contract.INVALID),
    ],
)
def test_a_successful_run_with_a_broken_output_is_incomplete(
    paths: HubPaths, spec: object, prepare: str | None, cause: str
) -> None:
    out = paths.home / "out.md"
    if prepare == "stale":
        out.write_text("x")
        _age(out, 30)
    elif prepare is not None:
        out.write_text(prepare)
    rep = runner.run_job(paths, _job([spec]), env=_env())  # type: ignore[list-item]
    assert rep.status == "incomplete"
    assert rep.contract and rep.contract[0]["cause"] == cause
    assert rep.contract[0]["path"] == "~/out.md"
    row = _history(paths)[-1]
    assert row["status"] == "incomplete" and row["contract"] == rep.contract
    js = load_state(paths)["jobs"]["mine"]
    # the due logic is unchanged: the steps passed, so no re-run loop
    assert js["last_status"] == "incomplete" and js["last_success"]
    assert js["contract"] == rep.contract
    text = runner.render_report(rep)
    assert f"output {cause}: ~/out.md" in text
    assert "output(s) broken: ~/out.md" in rep.summary()


def test_plain_string_writes_still_pass_when_the_output_exists(
    paths: HubPaths,
) -> None:
    out = paths.home / "out.md"
    rep = runner.run_job(paths, _job(["~/out.md"]), env=_env({out: "x"}))
    assert rep.status == "ok" and rep.contract == []


def test_a_failed_run_is_not_checked(paths: HubPaths) -> None:
    rep = runner.run_job(paths, _job(["~/never.md"]), env=_env(rc=1))
    assert rep.status == "failed" and rep.contract == []


def test_a_job_without_writes_runs_as_before(paths: HubPaths) -> None:
    rep = runner.run_job(paths, _job([]), env=_env())
    assert rep.status == "ok" and rep.contract == []


def test_an_old_schedule_json_loads_and_saves_unchanged(paths: HubPaths) -> None:
    old = {
        "version": 1,
        "jobs": {
            "mine": {
                "steps": [{"argv": ["mytool"], "timeout_s": 900}],
                "every_minutes": 60,
                "writes": ["~/.agents/out.md"],
                "enabled": True,
            }
        },
    }
    f = schedule_file(paths)
    f.write_text(json.dumps(old, indent=2, sort_keys=True) + "\n")
    jobs = load_jobs(paths)
    jobs["mine"].validate()
    assert jobs["mine"].writes == ["~/.agents/out.md"]
    save_jobs(paths, jobs)
    saved = json.loads(f.read_text())["jobs"]["mine"]
    assert saved["writes"] == ["~/.agents/out.md"]  # still a plain string
    assert load_jobs(paths)["mine"] == jobs["mine"]


# ---- built-in contracts -------------------------------------------------------------
def _workgraph_job_names() -> set[str]:
    """Every job name a workgraph module defines (``JOB``, ``FRESH_JOB``, ...)
    plus the built-ins: a new job without a contract fails here."""
    import importlib
    import pkgutil

    import workgraph.agents as agents

    names = {builtin_job(k).name for k in BUILTINS}
    for mod in pkgutil.walk_packages(agents.__path__, "workgraph.agents."):
        if not mod.name.endswith(
            (
                "cli",
                "officequeue",
                "reranker",
                "siteindex_run",
                "talks_discover",
                "cli_leads",
                "cli_coding",
                "cli_presence",
                "cli_metrics",
            )
        ):
            continue
        m = importlib.import_module(mod.name)
        for attr, value in vars(m).items():
            if attr.endswith("JOB") and attr.isupper() and isinstance(value, str):
                names.add(value)
    return names


def test_every_job_workgraph_offers_has_a_contract() -> None:
    names = _workgraph_job_names()
    assert {"study", "career-leads", "study-sites-alive", "evolve"} <= names
    # the jobs `schedule add` sets up with a workgraph command (no builder)
    names |= {
        "study-sites-status",
        "runtime-bench",
        "skills-park",
        "components-revalidate",
        "feedback-loop",
    }
    missing = sorted(n for n in names if not contracts.BUILTIN.get(n))
    assert not missing, f"workgraph jobs without an output contract: {missing}"
    for name, raw in contracts.BUILTIN.items():
        assert contract.parse_all(raw), name


def test_builtin_contract_applies_to_workgraph_jobs_only() -> None:
    mine = Job("health", [Step(["mytool"])], every_minutes=60, writes=["~/a"])
    assert [o.path for o in contracts.outputs(mine)] == ["~/a"]
    wg = Job("health", [Step(["workgraph", "agents"])], every_minutes=60)
    assert len(contracts.outputs(wg)) == len(contracts.BUILTIN["health"])
    own = Job(
        "health",
        [Step(["workgraph", "agents"])],
        every_minutes=60,
        writes=[{"path": "~/mine.md", "fresh_within": "1h"}],
    )
    assert [o.path for o in contracts.outputs(own)] == ["~/mine.md"]


# ---- CLI ----------------------------------------------------------------------------
def _cli(paths: HubPaths, *argv: str) -> int:
    import argparse

    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="x")
    schedule_cli.add_schedule_parser(sub)
    args = p.parse_args(["schedule", *argv])
    return schedule_cli.cmd_schedule(args, paths)


def test_contract_command_sets_and_status_shows_the_verdict(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    save_jobs(paths, {"mine": _job([])})
    spec = '{"path": "~/out.md", "fresh_within": "26h"}'
    assert _cli(paths, "contract", "mine", "--writes", spec) == 0
    assert load_jobs(paths)["mine"].writes == [
        {"path": "~/out.md", "fresh_within": "26h"}
    ]
    assert "~/out.md (fresh 26h)" in capsys.readouterr().out
    assert _cli(paths, "status", "mine") == 0
    assert "not checked, never ran" in capsys.readouterr().out
    runner.run_job(paths, load_jobs(paths)["mine"], env=_env())
    assert _cli(paths, "status", "mine") == 0
    assert "contract BROKEN: output-missing: ~/out.md" in capsys.readouterr().out
    out = paths.home / "out.md"
    runner.run_job(paths, load_jobs(paths)["mine"], env=_env({out: "x"}))
    assert _cli(paths, "status", "mine") == 0
    assert "contract ok (1 output(s))" in capsys.readouterr().out
    assert _cli(paths, "contract", "mine", "--clear") == 0
    assert "mine: no contract" in capsys.readouterr().out
    assert _cli(paths, "contract", "mine", "--writes", '{"path": ""}') == 2
    assert _cli(paths, "contract", "nope") == 2


def test_add_takes_a_contract_or_a_plain_path_in_writes(paths: HubPaths) -> None:
    spec = '{"path": "~/out/*.pdf", "min_bytes": 1}'
    assert (
        _cli(
            paths,
            "add",
            "mine",
            "--step",
            "true",
            "--every",
            "60",
            "--writes",
            spec,
            "--writes",
            "~/plain.md",
        )
        == 0
    )
    assert load_jobs(paths)["mine"].writes == [
        {"path": "~/out/*.pdf", "min_bytes": 1},
        "~/plain.md",
    ]
