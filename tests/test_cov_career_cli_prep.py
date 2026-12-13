# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career kata|estimate|offer|research`` edge paths
(``cli_prep``, ADR-0081).

Test runs, models, fetches and the website index are faked; the hub lives in
tmp_path.
"""

from __future__ import annotations

import argparse
import builtins
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.career import cli as career_cli
from workgraph.agents.career import cli_prep, kata, lld_solid, mock, offer
from workgraph.agents.career import config as cfgmod
from workgraph.agents.context import HubPaths
from workgraph.agents.study import index_source


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


@pytest.fixture
def cfg() -> cfgmod.CareerConfig:
    return cfgmod.CareerConfig()


@pytest.fixture(autouse=True)
def quiet_index(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: None)
    monkeypatch.setattr(index_source, "for_topics", lambda *a, **k: [])
    monkeypatch.setattr(index_source, "company", lambda *a, **k: {})


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    cli_prep.add_parsers(p.add_subparsers(dest="career_command"))
    return p.parse_args(argv)


def _inputs(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> None:
    it: Iterator[str] = iter(answers)

    def fake_input(prompt: str = "") -> str:
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr(builtins, "input", fake_input)


# --- kata ----------------------------------------------------------------


def test_kata_list_shows_recent_checks(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = [
        {"at": "2026-12-01T09:30:00", "kata": "lru-cache", "passed": 5, "total": 6,
         "minutes": 41.2, "limit": 45, "overall": 7.25},
        {"at": "2026-12-02T09:30:00", "kata": "parking-lot", "passed": 0,
         "total": 4, "minutes": 12, "limit": 60, "overall": None},
    ]  # fmt: skip
    monkeypatch.setattr(kata, "history", lambda p, name=None: rows)
    assert cli_prep._kata(_parse(["kata"]), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "lru-cache" in out and "Recent checks:" in out
    assert "tests 5/6  41/45 min  grade 7.2" in out
    assert "tests 0/4  12/60 min  grade -" in out


def test_kata_list_without_history(
    paths: HubPaths, cfg: cfgmod.CareerConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_prep._kata(_parse(["kata", "list"]), paths, cfg) == 0
    assert "Recent checks" not in capsys.readouterr().out


def test_kata_start_default_dir(
    paths: HubPaths, cfg: cfgmod.CareerConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _parse(["kata", "start", "lru-cache", "--minutes", "20"])
    assert cli_prep._kata(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Limit:    20 min" in out
    folder = Path(out.split("Folder:   ")[1].splitlines()[0])
    assert folder.is_dir() and folder.is_relative_to(paths.agents_dir)
    assert (folder / "PROBLEM.md").is_file()


@pytest.fixture
def kata_fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "tests": {"ok": False, "passed": 1, "total": 3, "errors": 2,
                  "error": "collection failed", "output": "line1\nFAILED x"},
        "minutes": 50.0,
        "recorded": [],
    }  # fmt: skip
    monkeypatch.setattr(kata, "read_meta", lambda f: {"minutes": 45, "kata": "k"})
    monkeypatch.setattr(kata, "pytest_missing", lambda: False)
    monkeypatch.setattr(kata, "elapsed_minutes", lambda m, now: state["minutes"])
    monkeypatch.setattr(kata, "run_tests", lambda f: state["tests"])
    monkeypatch.setattr(kata, "static_review", lambda f: {"classes": 1})
    monkeypatch.setattr(lld_solid, "table", lambda rep: ["| metric | 1 |"])
    monkeypatch.setattr(lld_solid, "facts", lambda rep: "facts: 1 class")
    monkeypatch.setattr(
        kata,
        "result_row",
        lambda meta, tests, minutes, now, graded, rep: {"id": "k1", "graded": graded},
    )
    monkeypatch.setattr(kata, "record", lambda p, row: state["recorded"].append(row))
    return state


def test_kata_check_reports_failures_and_overtime(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    tmp_path: Path,
    kata_fakes: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = _parse(["kata", "check", str(tmp_path), "--no-judge"])
    assert cli_prep._kata(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "tests: collection failed" in out
    assert "Tests: 1/3 passed, 2 error(s)" in out
    assert "Time:  50 of 45 min (5 over)" in out
    assert "FAILED x" in out and "| metric | 1 |" in out
    assert "saved kata check k1 to katas.jsonl" in out
    assert kata_fakes["recorded"] == [{"id": "k1", "graded": None}]


def test_kata_check_without_pytest(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    tmp_path: Path,
    kata_fakes: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kata, "pytest_missing", lambda: True)
    with pytest.raises(RuntimeError, match="pytest is not installed"):
        cli_prep._kata(_parse(["kata", "check", str(tmp_path)]), paths, cfg)


def test_kata_grade_paths(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    tmp_path: Path,
    kata_fakes: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    kata_fakes["tests"] = {"ok": True, "passed": 3, "total": 3}
    kata_fakes["minutes"] = 10.0
    args = _parse(["kata", "check", str(tmp_path)])

    # no code
    monkeypatch.setattr(kata, "candidate_code", lambda f: "  ")
    assert cli_prep._kata(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "no code to grade" in out and "Time:  10 of 45 min\n" in out

    # code but no model
    monkeypatch.setattr(kata, "candidate_code", lambda f: "class A: pass")
    assert cli_prep._kata(args, paths, cfg) == 0
    assert "Not graded (no local model)" in capsys.readouterr().out

    # model, every judge fails
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: ("chat", "w:9b", []))
    monkeypatch.setattr(mock, "judges_for", lambda inst, w, m: ["j1"])
    monkeypatch.setattr(mock, "grade", lambda *a: ([], [], ["j1: timeout"]))
    assert cli_prep._kata(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Grading the code with j1" in out and "judge failed: j1: timeout" in out
    assert kata_fakes["recorded"][-1]["graded"] is None

    # model, one verdict: the mock row is saved and printed
    (tmp_path / "PROBLEM.md").write_text("Build an LRU cache", encoding="utf-8")
    seen: dict[str, Any] = {}

    def fake_grade(rubric: Any, s: Any, judges: Any, facts: str) -> Any:
        seen["facts"], seen["problem"] = facts, s.turns[0]["text"]
        line = {"id": "code", "name": "Code", "status": "agreed", "score": 8.0,
                "reasons": ["clean"], "scores": [8, 8]}  # fmt: skip
        return [line], [{"model": "j1", "strong": [], "fix": []}], []

    monkeypatch.setattr(mock, "grade", fake_grade)
    assert cli_prep._kata(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Overall (agreed lines only): 8.0/10" in out
    assert seen["facts"] == "facts: 1 class"
    assert kata_fakes["recorded"][-1]["graded"]["kind"] == "lld"
    assert mock.history(paths, "lld")


# --- estimate --------------------------------------------------------------

EST = ["--dau", "1m", "--reads-per-user", "10", "--writes-per-user", "1",
       "--payload-kb", "2"]  # fmt: skip


def test_estimate_unknown_word(paths: HubPaths, cfg: cfgmod.CareerConfig) -> None:
    with pytest.raises(ValueError, match="did you mean `check`"):
        cli_prep._estimate(_parse(["estimate", "chek", *EST]), paths, cfg)


def test_estimate_json_and_pages(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli_prep._estimate(_parse(["estimate", *EST, "--json"]), paths, cfg) == 0
    figs = json.loads(capsys.readouterr().out)
    assert figs and {"key", "value", "kind", "formula"} <= set(figs[0])
    monkeypatch.setattr(index_source, "for_topics", lambda *a, **k: [{"u": 1}])
    monkeypatch.setattr(index_source, "block", lambda found, *a: ["How to estimate"])
    assert cli_prep._estimate(_parse(["estimate", *EST]), paths, cfg) == 0
    assert "How to estimate" in capsys.readouterr().out


def test_estimate_check_outputs(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.career import estimate

    with pytest.raises(ValueError, match="needs the answer text"):
        cli_prep._estimate(_parse(["estimate", "check", *EST]), paths, cfg)

    monkeypatch.setattr(estimate, "check", lambda text, figs: [])
    args = _parse(["estimate", "check", "nothing", *EST])
    assert cli_prep._estimate(args, paths, cfg) == 0
    assert "no figures found" in capsys.readouterr().out

    got = [
        {"text": "10k QPS", "ok": True, "expected": "11k QPS"},
        {"text": "3 servers", "ok": None},
        {"text": "1 PB", "ok": False, "expected": "2 TB", "ratio": 500.0,
         "nearest": "storage"},
    ]  # fmt: skip
    monkeypatch.setattr(estimate, "check", lambda text, figs: got)
    assert cli_prep._estimate(args, paths, cfg) == 1
    out = capsys.readouterr().out
    assert "ok   10k QPS (computed 11k QPS)" in out
    assert "?    3 servers: nothing computed" in out
    assert "OFF  1 PB: computed 2 TB (500x apart, storage)" in out
    args = _parse(["estimate", "check", "x", *EST, "--json"])
    assert cli_prep._estimate(args, paths, cfg) == 0  # JSON: the caller decides
    assert json.loads(capsys.readouterr().out)[0]["text"] == "10k QPS"


# --- offer / rehearse --------------------------------------------------------


def _add(paths: HubPaths, cfg: cfgmod.CareerConfig, company: str, base: str) -> None:
    args = _parse(["offer", "add", company, "--base", base, "--bonus-pct", "10"])
    assert cli_prep._offer(args, paths, cfg) == 0


def test_offer_list_json_and_empty(
    paths: HubPaths, cfg: cfgmod.CareerConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_prep._offer(_parse(["offer", "list"]), paths, cfg) == 0
    assert "no offers yet" in capsys.readouterr().out
    _add(paths, cfg, "Acme", "40l")
    capsys.readouterr()
    assert cli_prep._offer(_parse(["offer", "list", "--json"]), paths, cfg) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["company"] == "Acme"
    assert cli_prep._offer(_parse(["offer"]), paths, cfg) == 0  # compare default
    assert "Acme" in capsys.readouterr().out


def test_rehearse_named_offer_scores_and_scripts(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.career import negotiate

    _add(paths, cfg, "Acme", "40l")
    _add(paths, cfg, "Beta", "50l")
    capsys.readouterr()
    n = len(negotiate.LINES)
    # first line: names current pay (costs you); the rest: worth-based answers
    answers = ["I earn 20 lakh today", ""]
    answers += ["Based on what the role is worth and my other offers", ""] * (n - 1)
    _inputs(monkeypatch, answers)
    assert cli_prep._offer(_parse(["offer", "rehearse", "acme"]), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Recruiter call with Acme." in out
    assert "costs you:" in out and "    - " in out
    assert f"over {n} line(s)." in out
    assert out.count("Recruiter:") == n


def test_rehearse_stops_and_without_offers(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _inputs(monkeypatch, [])
    assert cli_prep._offer(_parse(["offer", "rehearse"]), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Recruiter call with the company." in out and "stopped" in out
    assert "Score" not in out

    _inputs(monkeypatch, ["what the role is worth", ""])
    assert cli_prep._offer(_parse(["offer", "rehearse"]), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Score" in out and "over 1 line(s)" in out

    _add(paths, cfg, "Gamma", "30l")
    capsys.readouterr()
    _inputs(monkeypatch, ["what the role is worth", ""])
    assert cli_prep._offer(_parse(["offer", "rehearse", "nobody"]), paths, cfg) == 0
    assert "Recruiter call with Gamma." in capsys.readouterr().out
    assert offer.load(paths)


# --- research ----------------------------------------------------------------


@pytest.fixture
def research_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from workgraph.agents.career import research
    from workgraph.agents.study import jd, targets

    state: dict[str, Any] = {"why": []}
    monkeypatch.setattr(
        jd,
        "load",
        lambda p, c: {"text": "We build payments at scale with Kafka.",
                      "skills": {"kafka": 2}, "url": "https://jobs/x"},
    )  # fmt: skip
    monkeypatch.setattr(
        targets,
        "all_targets",
        lambda p: [argparse.Namespace(company="ACME", role="Backend Engineer")],
    )

    def why(chat: Any, model: str, company: str, role: str, jd_: str, page: str):
        state["why"].append((model, company, role, page))
        if state.get("fail"):
            from workgraph.agents.localmodels.runtime import ModelRuntimeError

            raise ModelRuntimeError("model died")
        return ["payments at scale with Kafka", "invented fact about mars"]

    monkeypatch.setattr(research, "why_points", why)
    return state


def test_research_with_url_and_model(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    research_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.study import feeds, sites

    monkeypatch.setattr(feeds, "fetch", lambda url: b"<html>blog</html>")
    monkeypatch.setattr(sites, "page_text", lambda raw: ("t", "Our blog on Kafka"))
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: ("chat", "w:9b", []))
    args = _parse(["research", "Acme", "--url", "https://acme.dev/blog"])
    assert cli_prep._research(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "# Acme: Backend Engineer" in out
    assert "From: https://acme.dev/blog" in out
    assert research_env["why"] == [("w:9b", "Acme", "Backend Engineer",
                                    "Our blog on Kafka")]  # fmt: skip
    written = Path(out.strip().splitlines()[-1].removeprefix("wrote "))
    assert written.is_file() and "# Acme" in written.read_text(encoding="utf-8")


def test_research_model_failure_and_no_model(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    research_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: ("chat", "w:9b", []))
    research_env["fail"] = True
    assert cli_prep._research(_parse(["research", "Other"]), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "model failed (model died); writing without talking points" in out
    assert "# Other\n" in out

    research_env["why"].clear()
    assert (
        cli_prep._research(_parse(["research", "Acme", "--no-model"]), paths, cfg) == 0
    )
    assert research_env["why"] == []
    assert "wrote " in capsys.readouterr().out


def test_parser_offer_defaults() -> None:
    a = _parse(["offer", "add", "X", "--base", "10l"])
    assert (a.vest_years, a.currency, a.bonus_pct) == (4, "INR", 0.0)
