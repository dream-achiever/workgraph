# SPDX-License-Identifier: Apache-2.0
"""``career stories redact --out`` and ``career stories postmortem`` (ADR-0093
§9). The postmortem list, the answers and the judges are faked; no network."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli as career_cli
from workgraph.agents.career import cli_stories_safe as safe
from workgraph.agents.career import config as cfgmod
from workgraph.agents.career import mock, stories
from workgraph.agents.career import postmortems as pm
from workgraph.agents.career import postmortems_drill as pd

ENTRIES = [
    pm.Entry("k1", "danluu", "database", "Acme DB", "https://x/1", "DB fell over"),
    pm.Entry("k2", "danluu", "database", "Beta", "https://x/2", "Replica lag"),
    pm.Entry("k3", "k8s", "kubernetes", "Gamma", "https://x/3", "etcd full"),
]


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "home")


def _cfg() -> cfgmod.CareerConfig:
    return cfgmod.CareerConfig(private_terms=["Acme=a retailer"])


def _ns(**kw: Any) -> argparse.Namespace:
    base = {
        "category": "",
        "list": False,
        "refresh": False,
        "followups": 2,
        "no_judge": True,
    }
    base.update(kw)
    return argparse.Namespace(**base)


def _fake_list(monkeypatch: pytest.MonkeyPatch, done: dict[str, Any]) -> list[Any]:
    calls: list[Any] = []

    def load(p: Any, refresh: bool, log: Any) -> list[pm.Entry]:
        calls.append(refresh)
        log("fetched list")
        return ENTRIES

    monkeypatch.setattr(pm, "load", load)
    monkeypatch.setattr(pm, "practice", lambda p: {"done": done})
    return calls


def test_parsers_register_both_commands() -> None:
    p = argparse.ArgumentParser()
    safe.add_parsers(p.add_subparsers(dest="c"))
    a = p.parse_args(["postmortem", "--category", "database", "--list"])
    assert a.category == "database" and a.list and a.followups == 5
    a = p.parse_args(["redact", "s1", "--out", "x.md"])
    assert a.id == "s1" and a.out == "x.md" and not a.check


def test_redact_writes_owner_only_file(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stories.save(
        paths,
        {
            "stories": [
                {
                    "id": "s1",
                    "status": "draft",
                    "title": "Acme outage",
                    "context": "Acme checkout broke",
                }
            ]
        },
    )
    out = tmp_path / "safe.md"
    ns = argparse.Namespace(id="s1", all=False, check=False, out=str(out))
    assert safe._redact(ns, paths, _cfg()) == 0
    text = out.read_text()
    assert "Acme" not in text and text.endswith("\n")
    assert out.stat().st_mode & 0o077 == 0
    io = capsys.readouterr()
    assert f"wrote {out} (1 stories)" in io.out and "redacted:" in io.err


def test_postmortem_list_categories_and_entries(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _fake_list(monkeypatch, {"k1": {"drills": 1}})
    assert safe._postmortem(_ns(list=True, refresh=True), paths, _cfg()) == 0
    out = capsys.readouterr().out
    assert "fetched list" in out and calls == [True]
    assert "database" in out and "2 incidents, 1 practised" in out
    assert "kubernetes" in out and "1 incidents, 0 practised" in out
    assert safe._postmortem(_ns(list=True, category="database"), paths, _cfg()) == 0
    out = capsys.readouterr().out
    assert "[x] k1" in out and "[ ] k2" in out and "k3" not in out


def test_postmortem_empty_category_raises(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_list(monkeypatch, {})
    with pytest.raises(ValueError, match="no postmortems in category 'nope'"):
        safe._postmortem(_ns(category="nope"), paths, _cfg())


def test_postmortem_no_answer(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_list(monkeypatch, {})
    monkeypatch.setattr(pd, "run", lambda e, ask, say, n: {"answer": " "})
    assert safe._postmortem(_ns(category="kubernetes"), paths, _cfg()) == 0
    assert "no answer; nothing saved" in capsys.readouterr().out


def _got() -> dict[str, Any]:
    return {
        "answer": "I paged the DB team",
        "star": {"score": 8, "checks": {"result": True}, "tips": ["add numbers"]},
        "score": 6,
        "checklist": {"detection": True, "numbers": False},
        "turns": [{"who": "candidate", "text": "I paged"}],
    }


def test_postmortem_records_and_judges(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_list(monkeypatch, {})
    asked: list[str] = []
    monkeypatch.setattr(
        career_cli, "ask_lines", lambda prompt: asked.append(prompt) or "x"
    )

    def run(e: pm.Entry, ask: Any, say: Any, n: int) -> dict[str, Any]:
        assert ask("Q?") == "x" and n == 2
        return _got()

    monkeypatch.setattr(pd, "run", run)
    monkeypatch.setattr(pd, "record", lambda p, e, got, day: {"drills": 3, "card": 12})
    monkeypatch.setattr(
        career_cli, "try_models", lambda p, c: ("rt", "w:9b", [{"name": "j"}])
    )
    monkeypatch.setattr(mock, "load_rubric", lambda p, k: "rubric")
    monkeypatch.setattr(mock, "judges_for", lambda inst, w, m: ["j1"])
    monkeypatch.setattr(mock, "grade", lambda r, s, js: ([], [], ["j9 failed"]))
    monkeypatch.setattr(mock, "save", lambda *a: {"overall": 7.5, "judges": ["j1"]})
    args = _ns(category="database", no_judge=False)
    assert safe._postmortem(args, paths, _cfg()) == 0
    out = capsys.readouterr().out
    assert asked == ["Q?"]
    assert "STAR shape 8/10:" in out and "fix: add numbers" in out
    assert "Incident checklist 6/10:" in out
    assert "  x detection" in out and "    numbers" in out
    assert "judge failed: j9 failed" in out and "Judges (j1): 7.5/10" in out
    assert "practised 3x; review card #12" in out


def test_judge_skips_without_model_or_overall(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _ns(no_judge=False)
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: None)
    safe._judge(args, paths, _cfg(), _got())
    assert "no local model" in capsys.readouterr().out
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: ("rt", "w:9b", []))
    monkeypatch.setattr(mock, "load_rubric", lambda p, k: "rubric")
    monkeypatch.setattr(mock, "judges_for", lambda inst, w, m: [])
    monkeypatch.setattr(mock, "grade", lambda r, s, js: ([], [], []))
    monkeypatch.setattr(mock, "save", lambda *a: {"overall": None, "judges": []})
    safe._judge(args, paths, _cfg(), _got())
    assert "Judges" not in capsys.readouterr().out
    safe._judge(_ns(no_judge=True), paths, _cfg(), _got())
    assert capsys.readouterr().out == ""


def test_redact_check_all_and_missing_id(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [
        {"id": "s1", "status": "draft", "title": "Acme outage"},
        {"id": "s2", "status": "confirmed", "title": "A plain outage"},
        {"id": "s3", "status": "dropped", "title": "Acme again"},
    ]
    stories.save(paths, {"stories": rows})
    ns = argparse.Namespace(id=None, all=True, check=True, out=None)
    assert safe._redact(ns, paths, _cfg()) == 1
    out = capsys.readouterr().out
    assert "1 of 2 stories would change on export" in out and "s3" not in out
    with pytest.raises(ValueError, match="give a story id or --all"):
        safe._chosen(argparse.Namespace(id=None, all=False), paths)
