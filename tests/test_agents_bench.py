# SPDX-License-Identifier: Apache-2.0
"""Scored replay bench (plan v4 E18, ADR-0075)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.bench import ledger, runner
from workgraph.agents.bench.cases import Case, cases_hash, load_cases, matches, score
from workgraph.agents.bench.cli import cmd_compare, cmd_route, cmd_run
from workgraph.agents.context import HubPaths

# Answers by case input: a dict of fields, or "boom" (exit 1).
ANSWER_SCRIPT = r"""
import json, sys
req = json.load(sys.stdin)
answers = json.load(open(sys.argv[1]))
out = answers.get(str(req["input"]))
if out == "boom":
    sys.exit(1)
print("Sure! " + json.dumps(out or {}) + " done")
"""


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        capture_output=True,
        check=True,
    )


@pytest.fixture
def suite(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "repo"
    cases = root / "cases" / "triage"
    cases.mkdir(parents=True)
    (cases / "a.json").write_text(
        json.dumps(
            {
                "id": "a",
                "input": "disk full",
                "expected": {
                    "cause": "disk",
                    "severity": {"one_of": ["high", "critical"]},
                },
            }
        )
    )
    (cases / "b.yaml").write_text(
        "id: b\ninput: slow query\nexpected:\n"
        "  cause: {contains: index}\n  minutes: {min: 1, max: 30}\n"
    )
    (root / "prompt.md").write_text("You triage incidents.\n")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "suite")
    script = tmp_path / "answer.py"
    script.write_text(ANSWER_SCRIPT)
    answers = tmp_path / "answers.json"
    hub = tmp_path / "hub"
    (hub / ".agents").mkdir(parents=True)
    return {
        "root": root,
        "cases": cases,
        "prompt": root / "prompt.md",
        "script": script,
        "answers": answers,
        "hub": hub,
    }


def _answers(s: dict[str, Path], data: dict[str, Any]) -> None:
    s["answers"].write_text(json.dumps(data))


def _run(
    s: dict[str, Path], model: str = "m1", requires: list[str] | None = None
) -> int:
    args = argparse.Namespace(
        cases=str(s["cases"]),
        suite=None,
        prompt=str(s["prompt"]),
        skill=None,
        model=model,
        answer_command=f"{sys.executable} {s['script']} {s['answers']}",
        requires=requires or [],
        json=False,
    )
    return cmd_run(args, HubPaths(s["hub"]))


def _cmp(s: dict[str, Path]) -> int:
    args = argparse.Namespace(suite="triage", run="", json=False)
    return cmd_compare(args, HubPaths(s["hub"]))


GOOD = {
    "disk full": {"cause": "Disk ", "severity": "HIGH"},
    "slow query": {"cause": "missing index", "minutes": 12},
}


# ---- cases and scoring ----
def test_matchers() -> None:
    assert matches("disk", " Disk ")
    assert matches({"contains": "index"}, "a missing INDEX here")
    assert matches({"regex": r"^E\d+$"}, "E42") and not matches(
        {"regex": r"^E\d+$"}, "x"
    )
    assert matches({"one_of": ["high", "critical"]}, "Critical")
    assert matches({"min": 1, "max": 30}, 12) and not matches({"min": 1}, True)
    assert matches(["a", "B"], ["b", "a"]) and not matches(["a"], ["a", "b"])
    assert matches(3, 3) and not matches(3, "3")


def test_score_and_cases(suite: dict[str, Path], tmp_path: Path) -> None:
    cases = load_cases(suite["cases"])
    assert [c.id for c in cases] == ["a", "b"]
    assert score(cases[0], 'x {"cause": "disk", "severity": "low"} y') == (
        0.5,
        ["severity"],
    )
    assert score(cases[0], "no json") == (0.0, ["cause", "severity"])
    assert cases_hash(cases) == cases_hash(load_cases(suite["cases"]))
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "x.json").write_text('{"input": "i"}')
    with pytest.raises(ValueError, match="expected"):
        load_cases(bad)


# ---- run, ledger, compare ----
def test_run_compare_accepts_better_rejects_worse(suite: dict[str, Path]) -> None:
    _answers(
        suite,
        {
            "disk full": {"cause": "disk", "severity": "low"},
            "slow query": GOOD["slow query"],
        },
    )
    assert _run(suite) == 0
    assert _cmp(suite) == 0  # first valid run
    _answers(suite, GOOD)
    assert _run(suite) == 0
    assert _cmp(suite) == 0  # better
    _answers(suite, {"disk full": {}, "slow query": GOOD["slow query"]})
    assert _run(suite) == 0
    assert _cmp(suite) == 1  # worse than the best valid run
    history = ledger.runs(HubPaths(suite["hub"]), "triage")
    assert [r["total"] for r in history] == [0.75, 1.0, 0.5]
    rec = history[1]
    assert rec["valid"] is True and rec["runner"] == "command" and rec["commit"]
    assert len(rec["prompt_hash"]) == 16 and rec["scores"] == {"a": 1.0, "b": 1.0}


def test_unproven_runs_are_invalid_and_never_best(suite: dict[str, Path]) -> None:
    _answers(suite, {"disk full": GOOD["disk full"], "slow query": "boom"})
    _run(suite)
    _answers(suite, GOOD)
    _run(suite, requires=["command:false"])
    (suite["prompt"]).write_text("You triage incidents. Edited, not committed.\n")
    _run(suite)
    history = ledger.runs(HubPaths(suite["hub"]), "triage")
    assert [r["valid"] for r in history] == [False, False, False]
    assert history[0]["preconditions"]["all_answered"] is False
    assert history[0]["errors"] == {"b": "RuntimeError"}
    assert history[1]["preconditions"]["requires command:false"] is False
    assert history[2]["preconditions"]["sources_clean"] is False
    assert ledger.best_valid(history, history[0]["cases_hash"]) is None
    assert _cmp(suite) == 1  # an invalid run is never accepted


def test_route_picks_the_best_valid_model(suite: dict[str, Path]) -> None:
    hub = HubPaths(suite["hub"])
    _answers(suite, GOOD)
    _run(suite, model="small-4b")
    _answers(suite, {"disk full": GOOD["disk full"], "slow query": {}})
    _run(suite, model="large-9b")
    assert ledger.best_by_model(ledger.runs(hub, "triage"))[0][:2] == ("small-4b", 1.0)
    args = argparse.Namespace(suite="triage", kind="classify", write=True)
    assert cmd_route(args, hub) == 0
    data = json.loads((hub.agents_dir / "models.json").read_text())
    assert data["routes"] == {"classify": "small-4b"}


def test_cloud_model_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cloud"):
        runner.model_answer(HubPaths(tmp_path), "gpt-oss:120b-cloud")


def test_skill_prompt_and_command_payload(tmp_path: Path) -> None:
    hub = HubPaths(tmp_path)
    skill = hub.agents_dir / "skills" / "triage" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# triage skill\n")
    text, path = runner.load_prompt(hub, None, "triage")
    assert text == "# triage skill\n" and path == skill.resolve()
    with pytest.raises(ValueError):
        runner.load_prompt(hub, None, "../etc")
    system = runner.system_prompt(text, ["cause", "severity"])
    assert system.endswith("fields: cause, severity. No other text.")
    echo = runner.command_answer(
        [sys.executable, "-c", "import sys; print(sys.stdin.read())"]
    )
    out = echo("SYS", Case("c", {"k": 1}, {"f": 1}), ["f"])
    assert json.loads(out) == {"system": "SYS", "input": {"k": 1}, "fields": ["f"]}


def test_cli_end_to_end_through_main(
    suite: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--command`` must not clobber the top-level ``command`` (found live)."""
    from workgraph.__main__ import main

    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(suite["hub"]))
    _answers(suite, GOOD)
    argv = [
        "agents",
        "bench",
        "run",
        "--cases",
        str(suite["cases"]),
        "--prompt",
        str(suite["prompt"]),
        "--model",
        "m1",
        "--command",
        f"{sys.executable} {suite['script']} {suite['answers']}",
    ]
    assert main(argv) == 0
    assert "total 1.0" in capsys.readouterr().out
    assert main(["agents", "bench", "compare", "--suite", "triage"]) == 0
    assert "ACCEPTED" in capsys.readouterr().out
