# SPDX-License-Identifier: Apache-2.0
"""Revisit = recall first (recall.py), the topic gate (topic_gate.py) and the
STAR answer from your own story (star.py) on incident days."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import (
    curriculum,
    gate,
    learn,
    notes_out,
    reader,
    recall,
    runner,
    star,
    topic_gate,
    understand,
)
from workgraph.agents.study.curriculum import Pick, Role

D = dt.date(2026, 12, 7)
OLD = "2026-12-01-consistent-hashing"


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    home = tmp_path / "home"
    home.mkdir()
    return HubPaths(home=home)


def _old_pack(paths: HubPaths, name: str = OLD) -> dict[str, Any]:
    pack = {
        "concept": "Consistent hashing",
        "role": "backend-senior",
        "role_title": "Senior backend",
        "title": "Consistent hashing",
        "source": "curriculum",
        "understand": {"problem": "Adding a cache node moves almost every key."},
        "questions": [
            {
                "q": "Why does mod-N hashing move most keys when N changes?",
                "level": "senior",
                "answer_md": "Because every key's slot depends on N.",
                "check": {"status": "verified"},
            },
            {
                "q": "What do virtual nodes fix?",
                "level": "staff",
                "answer_md": "Uneven load.",
                "check": {"status": "fixed"},
            },
        ],
        "reading": [{"title": "Ring", "url": "https://example.org/ring"}],
        "notes_review": [{"file": "a.md", "heading": "", "problem": "x", "fix": "y"}],
    }
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "pack.json").write_text(json.dumps(pack), encoding="utf-8")
    return pack


# ------------------------------------------------------------------ recall
def test_revisit_pack_asks_first_and_keeps_the_checked_pack() -> None:
    old = {
        "title": "T",
        "questions": [{"q": "Q1?", "check": {"status": "verified"}}],
        "understand": {"problem": "p"},
        "notes_review": [{"file": "x"}],
        "generated_at": "old",
    }
    pack = recall.revisit_pack(old, OLD, "Consistent hashing", ["keys never move"], D)
    assert pack["source"] == "revisit" and pack["concept"] == "Consistent hashing"
    assert pack["questions"] == old["questions"]  # unchanged, already checked
    assert pack["understand"] == old["understand"]
    assert pack["notes_review"] == []  # the old pack already staged its fixes
    assert "generated_at" not in pack
    r = pack["recall"]
    assert r["from"] == OLD and r["days_ago"] == 6
    assert r["prompts"][0].startswith("Without looking: explain Consistent hashing")
    assert "keys never move" in r["prompts"][1] and r["prompts"][2] == "Q1?"
    md = recall.markdown(r)
    assert "6 days ago (2026-12-01)" in md and "1. Without looking" in md
    assert recall.markdown(None) == "" and recall.markdown({"prompts": []}) == ""


def test_load_old_needs_a_pack_with_questions(paths: HubPaths) -> None:
    packs = runner.packs_dir(paths)
    assert recall.load_old(packs, "") is None
    assert recall.load_old(packs, "2026-01-01-gone") is None
    _old_pack(paths)
    assert recall.load_old(packs, OLD) is not None
    empty = packs / "2026-12-02-empty"
    empty.mkdir()
    (empty / "pack.json").write_text(json.dumps({"title": "x", "questions": []}))
    assert recall.load_old(packs, empty.name) is None


def test_revisit_day_recalls_the_old_pack_without_a_model(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study import generate as gen

    _old_pack(paths)
    assert learn.note_weak(
        paths, f"{OLD}#1", 2, "keys never move", dt.date(2026, 12, 1)
    )

    def no_model(*a: Any, **k: Any) -> Any:
        raise AssertionError("a revisit must not write the pack again")

    monkeypatch.setattr(gen, "build_pack", no_model)
    monkeypatch.setattr(runner, "related_notes", lambda *a, **k: [])
    monkeypatch.setattr(runner, "reference_passages", no_model)
    monkeypatch.setattr(runner, "side_files", lambda *a, **k: {})
    monkeypatch.setattr(runner, "write_back", lambda *a, **k: {})
    monkeypatch.setattr(runner, "render_pack", lambda *a, **k: None)
    monkeypatch.setattr(runner, "publish_pdfs", lambda *a, **k: None)
    cfg = cfgmod.StudyConfig()
    now = dt.datetime.combine(D, dt.time(21, 0))
    got = runner.generate(
        paths,
        cfg,
        SimpleNamespace(writer="w", reviewer="r", reviewers=("r",), embedder=""),  # type: ignore[arg-type]
        lambda *a: "",
        None,
        now,
        lambda m: None,
    )
    pack = json.loads((got.pack_dir / "pack.json").read_text())
    assert pack["source"] == "revisit" and pack["recall"]["from"] == OLD
    assert "keys never move" in " ".join(pack["recall"]["prompts"])
    assert pack["questions"][0]["check"]["status"] == "verified"
    assert pack["reading"][0]["url"] == "https://example.org/ring"
    history = runner.load_state(paths)["history"]
    assert history[-1]["source"] == "revisit"
    assert learn.next_revisit(paths, [], D + dt.timedelta(days=30)) is None  # done


def test_revisit_without_the_old_pack_writes_it_again(paths: HubPaths) -> None:
    pick = Pick(Role("lld", "LLD", "f", ()), "T", "revisit", (), ("m",), of="gone")
    assert recall.load_old(runner.packs_dir(paths), pick.of) is None


# -------------------------------------------------------------- topic gate
GOAL = [("consistent", "hash"), ("rate", "limit")]


@pytest.mark.parametrize(
    ("concept", "why"),
    [
        ("Go programming: Hello World, Packages, and Modules", "beginner"),
        ("Machine learning: Generative AI Deep Dive", "broad survey"),
        ("Kubernetes overview", "broad survey"),
        ("Gardening for engineers", "not one of your goal topics"),
        ("Consistent hashing with bounded loads", ""),
        ("Operating system fundamentals: processes vs threads", ""),  # goal: CS
    ],
)
def test_topic_gate_reasons(concept: str, why: str) -> None:
    role = Role("x", "X", "processes threads scheduling", ("Operating systems",))
    got = topic_gate.why_not(concept, GOAL, role)
    assert (why in got) if why else got == ""


def test_topic_gate_without_goals_keeps_only_the_level_rules() -> None:
    assert topic_gate.why_not("Gardening for engineers", [], None) == ""
    assert topic_gate.why_not("Intro to Python syntax", [], None)


def test_picker_skips_off_goal_proposals_and_basics() -> None:
    role = Role("r", "R", "caching", ())
    proposals = iter(["Gardening", "Consistent hashing at scale"])
    fits = lambda r, c: topic_gate.why_not(c, GOAL, r)  # noqa: E731
    pick = curriculum.next_concept(
        {"r": role},
        ["r"],
        [],
        propose=lambda r, past: next(proposals),
        basics=lambda done: "Intro to hashing",
        fits=fits,
    )
    assert pick.concept == "Consistent hashing at scale" and pick.source == "model"
    assert pick.off_goal == ""


def test_picker_keeps_a_day_when_every_proposal_is_off_goal() -> None:
    role = Role("r", "R", "", ())
    pick = curriculum.next_concept(
        {"r": role},
        ["r"],
        [],
        propose=lambda r, past: f"Gardening {len(past)}",
        fits=lambda r, c: "not one of your goal topics",
    )
    assert pick.concept == "Gardening 0" and pick.off_goal  # shown by the gate
    assert not gate.on_goal({"concept": pick.concept, "off_goal": pick.off_goal}).ok


def test_curriculum_concepts_are_not_judged() -> None:
    role = Role("r", "R", "", ("The agent loop",))
    pick = curriculum.next_concept(
        {"r": role}, ["r"], [], fits=lambda r, c: "never fits"
    )
    assert pick.concept == "The agent loop" and pick.source == "curriculum"


# -------------------------------------------------------------- your STAR
def _story(**kw: Any) -> dict[str, Any]:
    base = {
        "id": "7b83b89b0000",
        "status": "draft",
        "title": "Orion outage",
        "context": "The Orion order service timed out for 20 minutes.",
        "impact": "Checkout failed for many users.",
        "root_cause": "A cache stampede after a deploy.",
        "fix": "Request coalescing.",
        "lesson": "Warm caches before a deploy.",
        "themes": ["outage", "cache"],
        "leaks": [],
    }
    return {**base, **kw}


def test_pick_story_never_uses_one_that_leaks_and_prefers_confirmed() -> None:
    leaky = _story(id="a", leaks=["Orion"], status="confirmed")
    draft = _story(id="b")
    done = _story(id="c", status="confirmed", themes=["deploy"])
    assert star.pick_story("Incident command", [leaky]) is None
    assert star.pick_story("Incident command", [leaky, draft])["id"] == "b"  # type: ignore[index]
    assert star.pick_story("Incident command", [draft, done])["id"] == "c"  # type: ignore[index]


def test_from_story_sanitises_and_says_what_is_missing() -> None:
    block = star.from_story(_story(), ["Orion=the order service"])
    assert "Orion" not in json.dumps(block)
    assert block["situation"].startswith("The the order service")
    assert block["action"] == "Request coalescing."
    assert any("interview 7b83b89b" in t for t in block["todo"])  # no "my part" yet
    md = star.story_markdown(block)
    assert "- **Situation:**" in md and "To finish it:" in md
    assert star.story_markdown({}) == ""


def test_own_story_on_incident_days_only(paths: HubPaths) -> None:
    assert star.own_story(paths, "Consistent hashing") == {}
    none = star.own_story(paths, "Incident command for outages")
    assert none == {"todo": [f"write one incident story first: `{star.ADD}`"]}
    from workgraph.agents.career import stories

    stories.save(paths, {"stories": [_story()]})
    got = star.own_story(paths, "Incident command for outages")
    assert got["id"] == "7b83b89b" and got["situation"]


def test_gate_wants_your_story_on_an_incident_pack() -> None:
    concept = "Postmortems that prevent the next outage"
    bad = gate.on_goal({"concept": concept})
    assert not bad.ok and "STAR story" in bad.detail
    todo = gate.on_goal({"concept": concept, "star_story": {"todo": ["write one"]}})
    assert not todo.ok and "write one" in todo.detail
    ok = gate.on_goal({"concept": concept, "star_story": {"situation": "s"}})
    assert ok.ok
    assert gate.on_goal({"concept": "Consistent hashing"}).ok


def test_recall_and_star_render_in_notes_and_pdf(tmp_path: Path) -> None:
    pack = recall.revisit_pack(
        {
            "title": "Outage response",
            "questions": [
                {
                    "q": "Q?",
                    "level": "senior",
                    "answer_md": "A.",
                    "check": {"status": "verified"},
                }
            ],
        },
        OLD,
        "Outage response",
        ["paging everyone helps"],
        D,
    )
    pack["star_story"] = star.from_story(_story(my_role="I led it."), [])
    md = notes_out.note_markdown(pack, D.isoformat(), tmp_path)
    assert md.index(f"## {recall.TITLE}") < md.index("## Tell it as STAR")
    html = reader.html(pack, D.isoformat())
    assert f"{recall.TITLE} · 1/4" in html  # recall, concept, Q1, STAR
    assert "Concept of the day · 2/4" in html and f"{star.STAR_TITLE} · 4/4" in html


def test_understand_schema_forbids_empty_story_steps() -> None:
    props = understand.SCHEMA["properties"]
    assert all(props[f]["minLength"] >= 1 for f in understand.TEXT_FIELDS)
    assert understand.SCHEMA["properties"]["keep"]["minItems"] == 1
