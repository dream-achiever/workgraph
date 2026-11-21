# SPDX-License-Identifier: Apache-2.0
"""Basics first: primer section, prerequisite ledger, beginner packs (ADR-0077)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import basics, curriculum, models, notes_out, quiz, runner
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import generate as gen

D = dt.date(2026, 11, 21)
EVENING = dt.datetime(2026, 11, 21, 20, 0)

PRIMER_MD = """### In plain words
A ring of servers. Like seats at a round table.

### Prerequisites
- **Hash function**: turns a key into a number; the ring needs it.
- Modulo arithmetic: remainder after division, used by naive sharding.
- **Hash function**: duplicate, ignored.
1. Replication - copies of data on several nodes.

### Glossary
- **Virtual node**: one server at many ring points.

### Mental model
1. hash the key 2. walk clockwise

### Check yourself
- What moves when a node joins? About 1/N keys.
"""


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    return HubPaths(tmp_path / "hub")


class _Chat:
    """The shared FakeChat, plus a primer reply; keeps every prompt."""

    def __init__(self) -> None:
        from test_agents_study import FakeChat

        self.inner = FakeChat()
        self.prompts: list[str] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        self.prompts.append(user)
        if "re-invent this concept" in user:
            return PRIMER_MD
        return self.inner(model, system, user, max_tokens)


def _chat() -> _Chat:
    return _Chat()


# ---------------------------------------------------------------- ledger
def test_parse_prereqs_bold_colon_dash_dedupe_and_section_only() -> None:
    assert basics.parse_prereqs(PRIMER_MD) == [
        "Hash function",
        "Modulo arithmetic",
        "Replication",
    ]
    assert basics.parse_prereqs("### Glossary\n- **X**: y") == []
    many = "### Prerequisites\n" + "".join(f"- **P{i}**: t\n" for i in range(9))
    assert len(basics.parse_prereqs(many)) == basics.MAX_PREREQS


def test_record_mark_flag_and_next_gap() -> None:
    data: dict = {"items": {}}
    assert basics.record(data, ["Hash function", "Modulo"], "p1", D) == 2
    assert basics.record(data, ["hash  FUNCTION"], "p2", D) == 0  # same key
    assert data["items"]["hash function"]["packs"] == ["p1", "p2"]
    basics.mark(data, "Modulo", "known", D)
    assert basics.flag_pack(data, "p1", D) == ["Hash function"]  # known stays
    assert data["items"]["modulo"]["status"] == "known"
    assert basics.next_gap(data, set()) == "Hash function"
    assert basics.next_gap(data, {"hash function"}) is None  # already a pack
    with pytest.raises(ValueError):
        basics.mark(data, "x", "maybe", D)
    assert basics.counts(data) == {"new": 0, "gap": 1, "studied": 0, "known": 1}


def test_due_today_spaces_basics_days() -> None:
    h = [{"source": "curriculum"}, {"source": "basics"}]
    assert basics.due_today(h, 2) is False  # yesterday was a basics day
    assert basics.due_today([*h, {"source": "fresh"}], 2) is True
    assert basics.due_today([*h, {"source": "fresh"}], 3) is False
    assert basics.due_today([], 0) is False  # off
    assert basics.due_today(h, 1) is True  # every day allowed


def test_next_concept_takes_a_gap_first() -> None:
    roles = {"a": curriculum.Role("a", "A", "fa", ("A1", "A2"))}
    pick = curriculum.next_concept(roles, ["a"], [], basics=lambda _: "TCP")
    assert (pick.concept, pick.source) == ("TCP", "basics")
    pick = curriculum.next_concept(roles, ["a"], [], basics=lambda _: None)
    assert (pick.concept, pick.source) == ("A1", "curriculum")
    hist = [{"concept": "TCP"}]
    pick = curriculum.next_concept(roles, ["a"], hist, basics=lambda _: "TCP")
    assert pick.source == "curriculum"  # never the same basics twice


# ---------------------------------------------------------------- generate
def test_primer_is_reviewed_and_names_prerequisites() -> None:
    pick = curriculum.Pick(curriculum.Role("a", "A", "fa", ()), "Hashing", "curriculum")
    chat = _chat()
    pack = gen.build_pack(chat, "big", "small", pick, 3, lambda m: None)
    p = pack["primer"]
    assert p["prerequisites"] == ["Hash function", "Modulo arithmetic", "Replication"]
    assert p["check"]["reviewers"] == ["small"] and p["level"] == "basic"
    assert not any(gen.BEGINNER.strip()[:40] in u for u in chat.prompts)
    off = gen.build_pack(
        _chat(), "big", "small", pick, 3, lambda m: None, with_primer=False
    )
    assert "primer" not in off


def test_beginner_pack_teaches_from_first_principles() -> None:
    role = curriculum.Role("a", "A", "fa", ())
    pick = curriculum.Pick(role, "Hash function", "basics")
    chat = _chat()
    pack = gen.build_pack(chat, "big", "small", pick, 3, lambda m: None)
    assert {q["level"] for q in pack["questions"]} <= set(gen.BEGINNER_LEVELS)
    outline_prompt = next(u for u in chat.prompts if "Write the study outline" in u)
    assert "first principles" in outline_prompt


def test_notes_markdown_has_basics_first(tmp_path: Path) -> None:
    pick = curriculum.Pick(curriculum.Role("a", "A", "fa", ()), "Hashing", "curriculum")
    pack = gen.build_pack(_chat(), "big", "small", pick, 3, lambda m: None)
    md = notes_out.note_markdown(pack, "2026-11-21", tmp_path)
    assert md.index("## Basics first") < md.index("Hash function: turns"[:13])


# ---------------------------------------------------------------- runner + quiz
def test_generate_records_prereqs_then_teaches_a_gap(paths: HubPaths) -> None:
    cfg = cfgmod.StudyConfig(roles=["backend-senior"], questions=3, review_cards=0)
    roles = models.Roles("big", "small", "")
    logs: list[str] = []
    first = runner.generate(
        paths, cfg, roles, _chat(), None, EVENING - dt.timedelta(days=2), logs.append
    )
    data = basics.load(paths)
    assert data["items"]["hash function"]["packs"] == [first.pack_dir.name]
    assert any("study basics rate" in line for line in logs)
    # a weak quiz answer on that pack turns its prerequisites into gaps
    weak = quiz.flag_basics(paths, f"{first.pack_dir.name}#2", 2.0, D)
    assert weak == ["Hash function", "Modulo arithmetic", "Replication"]
    assert quiz.flag_basics(paths, f"{first.pack_dir.name}#2", 9.0, D) == []
    second = runner.generate(
        paths, cfg, roles, _chat(), None, EVENING - dt.timedelta(days=1), logs.append
    )
    pack = json.loads((second.pack_dir / "pack.json").read_text())
    assert (pack["source"], pack["concept"]) == ("basics", "Hash function")
    assert basics.load(paths)["items"]["hash function"]["status"] == "studied"
    third = runner.generate(paths, cfg, roles, _chat(), None, EVENING, logs.append)
    pack3 = json.loads((third.pack_dir / "pack.json").read_text())
    assert pack3["source"] != "basics"  # basics_every=2: interview track resumes
    history = runner.load_state(paths)["history"]
    assert [h["source"] for h in history][1] == "basics"


def test_basics_off_never_schedules_a_gap(paths: HubPaths) -> None:
    cfg = cfgmod.StudyConfig(roles=["backend-senior"], questions=3, basics_every=0)
    data = basics.load(paths)
    basics.mark(data, "TCP", "gap", D)
    basics.save(paths, data)
    got = runner.generate(
        paths, cfg, models.Roles("big", "small", ""), _chat(), None, EVENING, print
    )
    assert json.loads((got.pack_dir / "pack.json").read_text())["source"] != "basics"


# ---------------------------------------------------------------- cli + config
def _cli(paths: HubPaths, *argv: str) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    study_cli.add_study_parser(sub)
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


def test_cli_basics_mark_list_and_config(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "basics", "gap", "TCP handshake", "Hashing") == 0
    assert _cli(paths, "basics", "known", "Hashing") == 0
    assert _cli(paths, "basics") == 0
    out = capsys.readouterr().out
    assert "gap" in out and "TCP handshake" in out and "1 gap" in out
    assert _cli(paths, "basics", "list", "--status", "known", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in rows] == ["Hashing"]
    assert _cli(paths, "config", "--basics-every", "3", "--primer", "off") == 0
    cfg = cfgmod.load(paths)
    assert (cfg.basics_every, cfg.primer) == (3, False)
    with pytest.raises(ValueError):
        cfgmod.StudyConfig(basics_every=99).validate()


def test_cli_rate_marks_known_and_gap(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = basics.load(paths)
    basics.record(data, ["A", "B", "C"], "p", D)
    basics.save(paths, data)
    answers = iter(["y", "n", "q"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert _cli(paths, "basics", "rate") == 0
    st = {k: v["status"] for k, v in basics.load(paths)["items"].items()}
    assert st == {"a": "known", "b": "gap", "c": "new"}
