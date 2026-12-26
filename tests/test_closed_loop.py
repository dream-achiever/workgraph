# SPDX-License-Identifier: Apache-2.0
"""ADR-0113's closed loop: resume a run, never lose a real answer behind a
timeout, an idea proven by its metric, a reviewer that must earn its rank, no
restarts into the same failure, and balanced golden sets."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.evolve import config as cfgmod
from workgraph.agents.evolve import probes, proof, report, resume, runner, track
from workgraph.agents.hub import metrics
from workgraph.agents.improve import golden
from workgraph.agents.schedule import runner as jobs
from workgraph.agents.schedule.model import (
    FAILED_RETRIES_PER_DAY,
    Job,
    Step,
    due_reason,
    load_state,
    parked,
    save_jobs,
)

DAY = dt.date(2026, 12, 10)
NOW = dt.datetime(2026, 12, 10, 16, 0)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "a.txt").write_text("a\n")
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "t"],
        ["add", "."],
        ["commit", "-qm", "init"],
    ):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    return path


# ------------------------------------------------------------ resume, never redo
def _counting(tmp_path: Path, repo: Path) -> tuple[cfgmod.EvolveConfig, Path]:
    """A probe that writes one line, outside the repo, each time it runs."""
    seen = tmp_path / "runs.txt"
    seen.write_text("")
    script = tmp_path / "probe.py"
    script.write_text(f"open({str(seen)!r}, 'a').write('x\\n')\n")
    cfg = cfgmod.EvolveConfig(
        probes=[{"name": "slow", "run": f"{sys.executable} {script}", "cwd": str(repo)}]
    )
    return cfg, seen


def _run(paths: HubPaths, cfg: Any, now: dt.datetime, resumed: bool) -> dict[str, Any]:
    rec, _ = runner.run(
        paths, cfg, now, lambda m: None, None, with_ideas=False, resumed=resumed
    )
    return rec


def test_a_scheduled_rerun_takes_the_saved_probe_result(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probes, "builtin", lambda: [])
    repo = _repo(tmp_path / "r")
    cfg, seen = _counting(tmp_path, repo)
    runs = lambda: len(seen.read_text().splitlines())  # noqa: E731
    _run(paths, cfg, NOW, True)
    rec = _run(paths, cfg, NOW, True)
    assert runs() == 1 and rec["probes"][0]["status"] == "pass"
    assert any("not run again: slow" in n for n in rec["notes"])
    _run(paths, cfg, NOW, False)  # by hand: always fresh
    assert runs() == 2
    (repo / "a.txt").write_text("edited\n")  # uncommitted work: never reused
    _run(paths, cfg, NOW, True)
    _run(paths, cfg, NOW, True)
    assert runs() == 4
    subprocess.run(["git", "-C", str(repo), "commit", "-qam", "b"], check=True)
    _run(paths, cfg, NOW, True)  # a new commit is a new question
    assert runs() == 5
    _run(paths, cfg, NOW + dt.timedelta(days=1), True)  # and so is a new day
    assert runs() == 6


def test_a_probe_is_saved_before_the_run_ends(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probes, "builtin", lambda: [])
    cfg, seen = _counting(tmp_path, _repo(tmp_path / "r"))

    def killed(*a: Any, **k: Any) -> Any:
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(runner.signals, "collect", killed)
        with pytest.raises(KeyboardInterrupt):
            _run(paths, cfg, NOW, True)
    assert not runner.runs_dir(paths).exists()  # no record was written
    _run(paths, cfg, NOW, True)
    assert seen.read_text() == "x\n"


def test_resume_refuses_what_it_cannot_name(paths: HubPaths, tmp_path: Path) -> None:
    assert resume.key(probes.Probe("hub", ["x"])) == ""  # live state, no checkout
    assert resume.key(probes.Probe("p", ["x"], str(tmp_path))) == ""  # not git
    res = probes.ProbeResult("p", "error", -1, 0.0, "no such command")
    done: dict[str, Any] = {}
    resume.save(paths, "2026-12-10", done, "k", res)
    assert done == {}
    row = {"p": {"key": "k", "result": {"unknown": 1}}}
    assert resume.saved(row, "p", "k") is None  # an older shape: run it


# --------------------------------------------- a timeout is no answer, not a pass
def _record(paths: HubPaths, day: str, status: str) -> None:
    runner.runs_dir(paths).mkdir(parents=True, exist_ok=True)
    row = {"name": "t", "status": status, "exit": 1, "seconds": 1.0, "tail": ""}
    (runner.runs_dir(paths) / f"{day}.json").write_text(
        json.dumps({"day": day, "probes": [row]})
    )


def test_a_failure_after_a_timeout_is_still_a_regression(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probes, "builtin", lambda: [])
    _record(paths, "2026-12-07", "pass")
    _record(paths, "2026-12-08", "timeout")
    _record(paths, "2026-12-09", "timeout")
    cfg = cfgmod.EvolveConfig(
        probes=[{"name": "t", "run": f'{sys.executable} -c "raise SystemExit(1)"'}],
        regressions_to_work=False,
    )
    assert _run(paths, cfg, NOW, False)["regressions"] == ["t"]


def test_a_second_timeout_is_not_a_new_regression_and_says_not_measured(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(paths, "2026-12-08", "pass")
    _record(paths, "2026-12-09", "timeout")
    late = probes.ProbeResult("t", "timeout", -1, 9.0, "timed out after 9s")
    monkeypatch.setattr(runner, "all_probes", lambda cfg: [probes.Probe("t", ["x"])])
    monkeypatch.setattr(probes, "run", lambda p: late)
    rec = _run(paths, cfgmod.EvolveConfig(), NOW, False)
    assert rec["regressions"] == []
    assert rec["unmeasured"] == {"t": {"status": "pass", "day": "2026-12-08"}}
    text = (report.reports_dir(paths) / "latest.md").read_text()
    assert "timeout, not measured (last real result: pass on 2026-12-08)" in text
    assert report.last_answer({}) == "not measured (no real result yet)"


# ------------------------------------------------- an idea is proven by its metric
def _rows(values: dict[str, float], higher: bool = True) -> list[dict[str, Any]]:
    return [
        {"at": f"{d}T10:00:00", "feature": "f", "metric": "m", "value": v,
         "higher": higher}
        for d, v in values.items()
    ]  # fmt: skip


BEFORE = {"2026-12-01": 0.80, "2026-12-02": 0.82, "2026-12-03": 0.81}


def test_target_freezes_a_baseline_or_refuses() -> None:
    t = proof.target(_rows(BEFORE), "f:m")
    assert t["mean"] == 0.81 and t["higher"] is True and t["band"] > 0
    with pytest.raises(ValueError, match="FEATURE:METRIC"):
        proof.target(_rows(BEFORE), "f")
    with pytest.raises(ValueError, match="0 run"):
        proof.target(_rows(BEFORE), "f:other")


@pytest.mark.parametrize(
    ("after", "higher", "want"),
    [
        ([0.9, 0.9], True, "unknown"),  # too few runs is not a pass
        ([0.9, 0.92, 0.91], True, "pass"),
        ([0.81, 0.82, 0.82], True, "fail"),  # inside the noise
        ([0.9, 0.92, 0.91], False, "fail"),  # lower is better: it got worse
        ([0.7, 0.7, 0.7], False, "pass"),
    ],
)
def test_metric_outcome(after: list[float], higher: bool, want: str) -> None:
    later = {f"2026-12-{6 + n:02d}": v for n, v in enumerate(after)}
    rows = _rows(BEFORE | later, higher)
    target = proof.target(_rows(BEFORE, higher), "f:m")
    idea = {"target": target, "changed_on": "2026-12-05"}
    got = proof.outcome(idea, rows, DAY)
    assert got is not None and got[0] == want
    assert proof.outcome({}, rows, DAY) is None  # no target: as before


def test_idea_with_a_target_is_done_only_when_the_metric_rose(tmp_path: Path) -> None:
    (tmp_path / "new.py").write_text("")
    idea: dict[str, Any] = {
        "id": "IDEA-1", "status": "planned", "evidence": [{"path": "new.py"}],
        "target": proof.target(_rows(BEFORE), "f:m"),
    }  # fmt: skip

    def step(values: dict[str, float], day: dt.date) -> str:
        rows = _rows(BEFORE | values)
        track.update(
            idea, tmp_path, [], day, measure=lambda i: proof.outcome(i, rows, day)
        )
        return str(idea["status"])

    assert step({}, dt.date(2026, 12, 5)) == "in-progress"
    assert idea["changed_on"] == "2026-12-05"
    flat = {f"2026-12-{d:02d}": 0.81 for d in (6, 7, 8)}
    assert step(flat, dt.date(2026, 12, 8)) == "in-progress"
    assert "idea wrong, or the implementation" in idea["checks"][-1]["detail"]
    up = {f"2026-12-{d:02d}": 0.95 for d in (6, 7, 8)}
    assert step(up, dt.date(2026, 12, 9)) == "done"
    assert report.checks_total(idea) == idea["passed"] == 2


# ------------------------------------------------- the reviewer must earn its rank
def _idea(n: int, status: str, value: int, seen: int = 1) -> dict[str, Any]:
    return {"id": f"I{n}", "title": f"idea {n}", "status": status, "seen": seen,
            "created": "2026-12-01", "review": {"value": value}}  # fmt: skip


def _order(ideas: dict[str, Any]) -> list[str]:
    none: dict[str, Any] = {"added": [], "duplicates": [], "dropped": []}
    run = {"day": "2026-12-10", "ideas": none} | {
        k: [] for k in ("probes", "regressions", "recoveries", "signals")
    }
    text = report.render(run, ideas).split("## Waiting for your decision")[1]
    return [w for w in text.split() if w in ("I100", "I101")]


def test_reviewer_ranks_only_after_it_agrees_with_the_developer() -> None:
    waiting = {"a": _idea(100, "proposed", 3, seen=9), "b": _idea(101, "proposed", 5)}
    assert proof.agreement_line(waiting) == ""  # nothing decided yet
    said_yes = {str(n): _idea(n, "rejected", 4) for n in range(2)}
    assert proof.agreement(waiting | said_yes) == (0, 2)
    assert "0 of 2" in proof.agreement_line(waiting | said_yes)
    assert _order(waiting | said_yes) == ["I100", "I101"]  # by seen, as before
    agrees = {str(n): _idea(n, "done", 4) for n in range(proof.MIN_DECISIONS)}
    assert proof.reviewer_ranks(waiting | agrees)
    assert _order(waiting | agrees) == ["I101", "I100"]  # now by its score
    wrong = {str(n): _idea(n, "rejected", 5) for n in range(proof.MIN_DECISIONS)}
    assert not proof.reviewer_ranks(wrong)
    assert "stays advisory" in proof.agreement_line(wrong)


# ------------------------------------------------ no restarts into the same failure
def _state(count: int, day: str = "2026-12-10") -> dict[str, Any]:
    return {
        "last_status": "failed",
        "last_attempt": f"{day}T09:05:00",
        "failures": {"day": day, "count": count},
        "same_failure": {"day": day, "sig": "s", "count": count},
    }


def test_same_failure_parks_event_restarts_until_the_next_slot() -> None:
    job = Job("kit", [Step(["x"])], at=["18:45"], on=["login", "network-change"])
    spent = FAILED_RETRIES_PER_DAY + 1
    at = dt.datetime(2026, 12, 10, 9, 41)
    assert due_reason(job, _state(spent - 1), at, {"login"}) != ""  # budget left
    assert due_reason(job, _state(spent), at, {"login"}) == ""
    assert due_reason(job, _state(spent), at, {"login", "network-change"}) == (
        "event network-change"  # the network may be the cure
    )
    evening = dt.datetime(2026, 12, 10, 18, 46)
    assert due_reason(job, _state(spent), evening, {"login"}) == "slot 18:45"
    tomorrow = dt.datetime(2026, 12, 11, 9, 0)
    assert due_reason(job, _state(spent), tomorrow, {"login"}) == "event login"


def test_an_interval_job_is_never_parked() -> None:
    job = Job("sites", [Step(["x"])], every_minutes=10, on=["wake"])
    at = dt.datetime(2026, 12, 10, 9, 6)
    assert not parked(job, _state(50), at.date())
    assert due_reason(job, _state(50), at, {"wake"}) == "event wake"


def test_runs_count_the_same_failure_and_a_pass_clears_it(paths: HubPaths) -> None:
    job = Job("j", [Step(["x"])], at=["09:00"], notify="never")
    save_jobs(paths, {"j": job})
    tails = ["took 12s: KeyError", "took 98s: KeyError", "another error", ""]
    exits = [1, 1, 1, 0]

    def step(argv: list[str], timeout: int, log: Path, **kw: Any) -> jobs.StepResult:
        return jobs.StepResult(argv, exits.pop(0), 1.0, tails.pop(0))

    env = jobs.Env(step=step, now=lambda: NOW, notify=lambda t, m: True)
    counts = []
    for _ in range(3):
        jobs.run_job(paths, job, env=env, force=True)
        counts.append(load_state(paths)["jobs"]["j"]["same_failure"]["count"])
    assert counts == [1, 2, 1]  # numbers do not matter, a new error starts again
    jobs.run_job(paths, job, env=env, force=True)
    assert "same_failure" not in load_state(paths)["jobs"]["j"]


# ------------------------------------------------------------- balanced golden sets
def test_golden_balance_counts_use_cases_and_flags_problems(tmp_path: Path) -> None:
    f = tmp_path / "golden.toml"
    case = '[[case]]\nid = "{}"\nkind = "{}"\n'
    f.write_text("".join(case.format(n, "a" if n < 12 else "b") for n in range(15)))
    b = golden.balance(f)
    assert b.total == 15 and b.counts == {"a": 12, "b": 3}
    assert b.problems == [
        "b: 3 case(s), below 5",
        "a: 80% of the set, above 60%",
    ]
    f.write_text("".join(case.format(n, "ab"[n % 2]) for n in range(10)))
    assert golden.balance(f).problems == []
    f.write_text("not toml [")
    assert "not readable" in golden.balance(f).problems[0]
    f.write_text("")
    assert golden.balance(f).problems == ["no cases"]  # empty is not balanced
    assert golden.use_case({"errors": [1]}) == "planted error"
    assert golden.use_case({"missing": ["p"], "errors": []}) == "omission"
    assert golden.use_case({"errors": []}) == "clean"


def test_golden_report_reads_the_package_and_the_developers_file(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from workgraph.agents.improve import cli

    mine = paths.agents_dir / "study" / "golden.toml"
    mine.parent.mkdir(parents=True)
    mine.write_text('[[case]]\nid = "x"\n')
    assert mine in golden.files(paths)
    assert len(golden.files(paths)) >= 3  # study, career and mine
    parser = argparse.ArgumentParser()
    cli.add_improve_parser(parser.add_subparsers())
    args = parser.parse_args(["improve", "golden", "--strict"])
    assert cli.cmd_improve(args, paths) == 1
    assert "unbalanced: clean: 1 case(s), below 5" in capsys.readouterr().out
    args = parser.parse_args(["improve", "golden", "--json"])
    assert cli.cmd_improve(args, paths) == 0
    assert json.loads(capsys.readouterr().out)[0]["total"] > 0


def test_band_of_is_the_band_trends_uses() -> None:
    rows = _rows({f"2026-12-{d:02d}": v for d, v in ((1, 0.8), (2, 0.9), (3, 0.7),
                                                     (4, 0.8))})  # fmt: skip
    t = metrics.trends(rows)[0]
    mean, band = metrics.band_of([0.8, 0.9, 0.7])
    assert (t.mean, t.band) == (round(mean, 4), round(band, 4))
