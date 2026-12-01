# SPDX-License-Identifier: Apache-2.0
"""FDE customer simulator (ADR-0093 §8): data, matcher, session, grading."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_fde, fde_data, fde_grade, fde_sim
from workgraph.agents.career import config as cfgmod


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def test_builtin_scenarios_load() -> None:
    sc = fde_sim.scenarios()
    assert {"retail-triage", "partner-api", "bank-docs"} <= set(sc)
    for s in sc.values():
        assert s.persona and s.ask and len(s.hidden) >= 4 and s.minutes == 90
    assert [ln.id for ln in fde_sim.rubric().lines] == [
        "discovery", "communication", "tradeoffs", "scoping",
    ]  # fmt: skip


@pytest.mark.parametrize("kind", sorted(fde_data.SPECS))
def test_dataset_is_deterministic_and_has_planted_issues(
    kind: str, tmp_path: Path
) -> None:
    a, issues = fde_data.generate(kind, 7, tmp_path / "a")
    b, _ = fde_data.generate(kind, 7, tmp_path / "b")
    c, _ = fde_data.generate(kind, 8)
    assert a == b and a != c
    spec = fde_data.SPECS[kind]
    raw = a[spec.file]
    with pytest.raises(UnicodeDecodeError):
        raw.decode("utf-8")
    text = raw.decode("latin-1")
    lines = text.splitlines()
    assert len(lines) - 1 == fde_data.ROWS + 3
    assert len(set(lines)) == len(lines) - 3  # three exact duplicates
    assert ",," in text or ",\n" in text  # blanks
    assert "Z," in text and "+0" in text and "/2026 " in text  # dates and zones
    assert f"{spec.id_prefix}-000" in text and f" {spec.id_prefix}-" in text
    assert any(f"{v:g}" in text for v in spec.num_bad)
    ids = {i.id for i in issues}
    assert set(fde_data.GENERIC) <= ids
    assert (tmp_path / "a" / spec.file).read_bytes() == raw


def test_shipments_has_api_spec_and_429_log() -> None:
    files, issues = fde_data.generate("shipments", 1)
    assert (
        b"429" in files["partner_api.yaml"]
        and b"next_cursor" in files["partner_api.yaml"]
    )
    assert b",429," in files["sync_log.csv"]
    assert {"rate-limit-429", "pagination", "top-of-hour"} <= {i.id for i in issues}


def test_matcher_reveals_by_keyword_whole_word() -> None:
    sc = fde_sim.load(None, "partner-api")
    r = fde_sim.match("Do you hit a rate limit or 429s?", sc.hidden, [])
    assert r is not None and r.id == "rate-limit"
    assert fde_sim.match("Do you hit a rate limit?", sc.hidden, ["rate-limit"]) is None
    assert fde_sim.match("pages", sc.hidden, []) is not None
    assert fde_sim.match("tell me about the weather", sc.hidden, []) is None
    assert not fde_sim.mentions("catalogue", "log")  # whole words only


def test_grading_math() -> None:
    sc = fde_sim.load(None, "retail-triage")
    _, issues = fde_data.generate("tickets", 1)
    res = fde_sim.Result(revealed=["languages", "volume"], minutes_used=99.0)
    res.findings = {"issues": "duplicate rows, null customer ids, encoding latin-1"}
    cov = fde_grade.coverage(sc, issues, res, 90)
    assert cov["requirements"]["found"] == 2 and cov["requirements"]["total"] == 5
    assert set(cov["data_issues"]["ids"]) == {"duplicates", "nulls", "encoding"}
    assert cov["data_issues"]["total"] == 8 and cov["in_time"] is False
    want = 10 * (0.5 * 2 / 5 + 0.4 * 3 / 8 + 0.1 * (1 - 9 / 90))
    assert cov["score"] == round(want, 1)


def _script(lines: list[str]) -> Any:
    it = iter(lines)
    return lambda prompt: next(it)


def test_scripted_session_end_to_end_no_model(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career import cli

    monkeypatch.setattr(cli, "try_models", lambda *a: pytest.fail("no model"))
    p = argparse.ArgumentParser()
    cli_fde.add_parsers(p.add_subparsers(dest="career_command"))
    dest = tmp_path / "work"
    args = p.parse_args(["fde", "sim", "bank-docs", "--dir", str(dest), "--no-model"])
    out: list[str] = []
    monkeypatch.setattr(
        "builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))
    )
    ask = _script(
        [
            "/data",
            "Where will it run, can we use the cloud?",
            "What about PII and masking?",
            "What is the weather?",
            "/done",
        ]
    )
    long = _script(
        [
            "duplicates, null refs, mixed date formats, timezone offsets, "
            "IBAN in notes",
            "pilot on payslips first",
            "OCR quality",
        ]
    )
    rc = cli_fde._sim(args, paths, cfgmod.CareerConfig(), ask, long)
    assert rc == 0
    text = "\n".join(out)
    assert "documents.csv" in text and "data centre" in text and "IBAN" in text
    row = fde_grade.history(paths)[-1]
    assert row["coverage"]["requirements"]["ids"] == ["hosting", "pii"]
    assert set(row["coverage"]["data_issues"]["ids"]) == {
        "duplicates", "nulls", "date-formats", "timezones", "pii-in-text",
    }  # fmt: skip
    assert row["model"] is None and row["findings"]["plan"] == "pilot on payslips first"
    assert (dest / "BRIEF.md").is_file() and json.loads((dest / "fde.json").read_text())


def test_time_up_goes_to_findings() -> None:
    sc = fde_sim.load(None, "retail-triage")
    ticks = [0.0, 0.0]
    t = (ticks.pop(0) if ticks else 6000.0 for _ in iter(int, 1))
    said: list[str] = []
    res = fde_sim.run(
        sc, Path("/none"), 90, _script(["How many tickets per day?", "x", "y", "z"]),
        said.append, clock=lambda: next(t),
    )  # fmt: skip
    assert res.stopped == "time" and res.revealed == ["volume"]
    assert res.findings == {"issues": "x", "plan": "y", "risks": "z"}
    assert res.minutes_used == 100.0


def test_model_reply_keeps_numbers_or_falls_back() -> None:
    sc = fde_sim.load(None, "partner-api")
    req = sc.hidden[0]

    def good(m: str, s: str, u: str, n: int) -> str:
        return "Honestly, it's 100 requests a minute and three sites share one key."

    def bad(m: str, s: str, u: str, n: int) -> str:
        return "We have some limits, I think, nothing special really."

    assert "100" in fde_sim.model_reply((good, "m"))(sc, req, "q", 0)
    assert fde_sim.model_reply((bad, "m"))(sc, req, "q", 0) == req.reveal
    assert fde_sim.model_reply((bad, "m"))(sc, None, "q", 0) in fde_sim.NO_MATCH
