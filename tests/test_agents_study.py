# SPDX-License-Identifier: Apache-2.0
"""Daily study cards: config, roles, curriculum, generation, rendering (ADR-0077)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import curriculum, diagram, models, reader, render, runner
from workgraph.agents.study import generate as gen
from workgraph.agents.study.markdown import to_html

EVENING = dt.datetime(2026, 11, 19, 20, 0)
NOON = dt.datetime(2026, 11, 19, 13, 0)
MORNING = dt.datetime(2026, 11, 20, 8, 0)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    return HubPaths(tmp_path)


# ---------------------------------------------------------------- config
def test_quiet_hours_and_study_day() -> None:
    cfg = cfgmod.StudyConfig()
    assert cfg.in_quiet(NOON)
    assert not cfg.in_quiet(EVENING)
    assert not cfg.in_quiet(MORNING)
    assert not cfg.in_quiet(dt.datetime(2026, 11, 19, 18, 0))
    assert cfg.in_quiet(dt.datetime(2026, 11, 19, 11, 0))
    # the evening pack is still current next morning; a new day starts at 11:00
    assert cfg.study_day(EVENING) == dt.date(2026, 11, 19)
    assert cfg.study_day(MORNING) == dt.date(2026, 11, 19)
    assert cfg.study_day(NOON) == dt.date(2026, 11, 19)


def test_quiet_window_across_midnight() -> None:
    cfg = cfgmod.StudyConfig(quiet_from="23:00", quiet_to="06:00")
    assert cfg.in_quiet(dt.datetime(2026, 1, 1, 2, 0))
    assert not cfg.in_quiet(dt.datetime(2026, 1, 1, 12, 0))


def test_config_validation_and_roundtrip(paths: HubPaths) -> None:
    with pytest.raises(ValueError):
        cfgmod.StudyConfig(quiet_from="25:00").validate()
    with pytest.raises(ValueError):
        cfgmod.StudyConfig(questions=1).validate()
    cfg = cfgmod.StudyConfig(roles=["ai-engineer"], questions=5)
    cfgmod.save(paths, cfg)
    again = cfgmod.load(paths)
    assert again.roles == ["ai-engineer"] and again.questions == 5


# ---------------------------------------------------------------- models
def test_model_roles_skip_base_and_cloud() -> None:
    installed = [
        {"name": "qwen3.5:9b", "size": 7_600},
        {"name": "qwen3.5:4b", "size": 4_000},
        {"name": "qwen2.5-coder:1.5b-base", "size": 900},
        {"name": "qwen3-embedding:0.6b", "size": 600},
        {"name": "gpt-oss:120b-cloud", "size": 10},
    ]
    roles = models.pick(installed, {})
    assert (roles.writer, roles.reviewer, roles.embedder) == (
        "qwen3.5:9b",
        "qwen3.5:4b",
        "qwen3-embedding:0.6b",
    )
    assert (
        "qwen2.5-coder:1.5b-base" in roles.skipped
        and "gpt-oss:120b-cloud" in roles.skipped
    )
    assert models.pick(installed, {"writer": "x:1b"}).writer == "x:1b"
    with pytest.raises(ValueError):
        models.pick([{"name": "e:embed", "size": 1}], {})


def test_reviewer_comes_from_another_family() -> None:
    installed = [
        {"name": "gpt-oss:20b", "size": 13},
        {"name": "qwen3.5:9b", "size": 7},
        {"name": "qwen3.5:4b", "size": 4},
        {"name": "gemma3:1b", "size": 1},
    ]
    roles = models.pick(installed, {})
    # the largest other-family model judges, so it does not also review
    assert (roles.writer, roles.judge, roles.reviewer) == (
        "gpt-oss:20b",
        "qwen3.5:9b",
        "qwen3.5:4b",
    )
    same = models.pick(installed[1:3], {})
    # two models: nobody else is left to judge, so the writer does
    assert (same.writer, same.reviewer, same.judge) == (
        "qwen3.5:9b",
        "qwen3.5:4b",
        "qwen3.5:9b",
    )
    assert models.family("hf.co/org/Qwen3.5:9b") == "qwen"
    assert models.family("gpt-oss:20b") == "gpt-oss"


def test_single_model_reviews_itself() -> None:
    roles = models.pick([{"name": "only:4b", "size": 1}], {})
    assert roles.writer == roles.reviewer == "only:4b" and roles.embedder == ""


# ---------------------------------------------------------------- curriculum
def _roles() -> dict[str, curriculum.Role]:
    return {
        "a": curriculum.Role("a", "A", "fa", ("A1", "A2")),
        "b": curriculum.Role("b", "B", "fb", ("B1",)),
    }


def test_roles_take_turns_and_skip_done() -> None:
    roles = _roles()
    assert curriculum.next_concept(roles, ["a", "b"], []).concept == "A1"
    assert (
        curriculum.next_concept(roles, ["a", "b"], [{"concept": "A1"}]).concept == "B1"
    )
    hist = [{"concept": "A1"}, {"concept": "B1"}]
    assert curriculum.next_concept(roles, ["a", "b"], hist).concept == "A2"
    with pytest.raises(ValueError):
        curriculum.next_concept(roles, ["zzz"], [])


def test_exhausted_role_asks_model_and_rejects_near_duplicates() -> None:
    roles = _roles()
    hist = [{"concept": "B1"}]
    proposals = iter(["B1", "Almost B1", "Fresh idea"])
    vectors = {"Almost B1": [1.0, 0.0], "B1": [1.0, 0.01], "Fresh idea": [0.0, 1.0]}
    pick = curriculum.next_concept(
        roles,
        ["b"],
        hist,
        propose=lambda role, past: next(proposals),
        embed=lambda texts: [vectors[t] for t in texts],
    )
    assert (pick.concept, pick.source) == ("Fresh idea", "model")


def test_builtin_curriculum_loads_and_user_file_extends(paths: HubPaths) -> None:
    extra = cfgmod.study_dir(paths) / "curriculum.toml"
    extra.parent.mkdir(parents=True)
    extra.write_text(
        '[roles.ai-engineer]\nconcepts = ["My extra"]\n'
        '[roles.sre]\ntitle = "SRE"\nconcepts = ["SLOs"]\n'
    )
    roles = curriculum.load_roles(paths)
    assert {"backend-senior", "ai-engineer", "forward-deployed", "sre"} <= set(roles)
    assert roles["ai-engineer"].concepts[-1] == "My extra"
    assert len(roles["backend-senior"].concepts) > 20


# ---------------------------------------------------------------- generation
OUTLINE = {
    "title": "Consistent hashing",
    "one_liner": "Keys map to a ring.",
    "why_it_matters": "Sharding.",
    "key_points": ["p1", "p2"],
    "diagram": {
        "kind": "flow",
        "nodes": [{"id": "a", "label": "Key"}, {"id": "b", "label": "Ring"}],
        "edges": [{"from": "a", "to": "b"}],
    },
    "comparison": {
        "kind": "table",
        "columns": ["Option", "Use"],
        "rows": [["mod N", "static"]],
    },
    "pitfalls": ["x"],
    "questions": [
        {"q": "What is it?", "level": "basic"},
        {"q": "Why vnodes?", "level": "weird"},
        {"q": "Hot keys?", "level": "staff"},
    ],
}
ANSWER = (
    "Direct answer.\n\n### How it works\n1. hash\n2. walk\n\n```diagram\n"
    '{"kind":"sequence","actors":["C","S"],'
    '"messages":[{"from":"C","to":"S","label":"get"}]}\n```'
)


class FakeChat:
    def __init__(
        self, review_ok: bool = True, judge_agrees: bool = True, fix_works: bool = True
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self.review_ok = review_ok
        self.judge_agrees = judge_agrees
        self.fix_works = fix_works

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        self.calls.append((model, user[:30]))
        if "Write the study outline" in user:
            return "Sure!\n```json\n" + json.dumps(OUTLINE) + "\n```"
        if "check an interview answer" in user:
            ok = self.review_ok or ("Fixed answer" in user and self.fix_works)
            return json.dumps(
                {"ok": ok, "issues": [] if ok else ["wrong claim"], "tldr": "Short."}
            )
        if "Another reviewer says" in user:
            n = user.count("\n- ") + len(re.findall(r"^\d+\. ", user, re.M))
            # a revision is judged on the earlier errors too: a fair judge
            # rejects an error the fixed answer no longer makes
            fixed = "Fixed answer" in user and self.fix_works
            return json.dumps(
                {
                    "verdicts": [
                        {"n": i, "valid": self.judge_agrees and not fixed, "why": "."}
                        for i in range(1, max(n, 1) + 1)
                    ]
                }
            )
        if "reviewer found" in user:
            return "Fixed answer that is long enough. " * 10
        return "<think>hmm</think>" + ANSWER


def test_parse_json_tolerates_fences_and_think() -> None:
    assert gen.parse_json('<think>{"x":1}</think> text {"a": {"b": 2}} tail') == {
        "a": {"b": 2}
    }
    with pytest.raises(ValueError):
        gen.parse_json("no json")


def test_split_answer_extracts_diagram() -> None:
    body, spec = gen.split_answer(ANSWER)
    assert "```diagram" not in body and spec and spec["kind"] == "sequence"
    body, spec = gen.split_answer("text\n```diagram\n{broken\n```")
    assert spec is None


def test_build_pack_normalises_levels_and_reviews() -> None:
    pick = curriculum.Pick(_roles()["a"], "Consistent hashing", "curriculum")
    chat = FakeChat()
    pack = gen.build_pack(chat, "big", "small", pick, 3, lambda m: None)
    assert [q["level"] for q in pack["questions"]] == ["basic", "intermediate", "staff"]
    assert (
        pack["questions"][0]["tldr"] == "Short." and not pack["questions"][0]["revised"]
    )
    assert {m for m, _ in chat.calls} == {"big", "small"}


def test_reviewer_issues_trigger_one_revision() -> None:
    pick = curriculum.Pick(_roles()["a"], "C", "curriculum")
    pack = gen.build_pack(
        FakeChat(review_ok=False), "big", "small", pick, 3, lambda m: None
    )
    q = pack["questions"][0]
    assert q["revised"] and q["answer_md"].startswith("Fixed answer")
    assert q["diagram"]["kind"] == "sequence"  # kept from the first draft
    assert q["check"]["status"] == "fixed" and q["check"]["confirmed"] == [
        "wrong claim"
    ]
    assert "1 confirmed error(s) fixed" in gen.check_label(q)


def test_wrong_reviewer_claims_are_rejected_not_applied() -> None:
    pick = curriculum.Pick(_roles()["a"], "C", "curriculum")
    chat = FakeChat(review_ok=False, judge_agrees=False)
    pack = gen.build_pack(chat, "big", "small", pick, 3, lambda m: None)
    q = pack["questions"][0]
    assert not q["revised"] and not q["answer_md"].startswith("Fixed answer")
    assert q["check"]["status"] == "verified"
    assert q["check"]["rejected"] == ["wrong claim"] and q["review_issues"] == []
    assert not any("reviewer found" in u for _, u in chat.calls)
    assert "1 wrong reviewer claim(s) ignored" in gen.check_label(q)


def test_revision_that_is_not_better_is_discarded() -> None:
    pick = curriculum.Pick(_roles()["a"], "C", "curriculum")
    chat = FakeChat(review_ok=False, fix_works=False)
    pack = gen.build_pack(chat, "big", "small", pick, 3, lambda m: None)
    q = pack["questions"][0]
    assert not q["revised"] and not q["answer_md"].startswith("Fixed answer")
    assert q["check"]["status"] == "disputed" and q["review_issues"] == ["wrong claim"]
    assert gen.check_label(q).startswith("open points")


def test_tldr_drops_critiques() -> None:
    assert gen._tldr({"tldr": "Adding a node moves about 1/N of keys."}) != ""
    assert gen._tldr({"tldr": "The answer incorrectly claims SHA-1 is safe."}) == ""
    assert gen._tldr(None) == ""


def test_old_packs_still_label() -> None:
    assert gen.check_label({"revised": True}) == "revised after review"
    assert gen.check_label({}) == ""


# ---------------------------------------------------------------- rendering
def test_diagrams_render_and_bad_specs_are_empty() -> None:
    assert "<svg" in diagram.render(OUTLINE["diagram"])
    assert "<svg" in diagram.render(
        {
            "kind": "sequence",
            "actors": ["A", "B"],
            "messages": [{"from": "A", "to": "B", "label": "hi"}],
        }
    )
    assert "<table" in diagram.render(OUTLINE["comparison"])
    assert diagram.render({"kind": "flow", "nodes": [{"id": "a"}]}) == ""
    assert diagram.render("nope") == ""
    cyc = {
        "nodes": [{"id": "a", "label": "<b>"}, {"id": "b"}],
        "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "a"}],
    }
    out = diagram.render(cyc)
    assert "<b>" not in out and "&lt;b&gt;" in out


def test_markdown_escapes_and_formats() -> None:
    out = to_html(
        "# Head\nText **bold** and `x<y`\n\n- a\n- b\n\n```\n<script>\n```\n\n"
        "| A | B |\n|---|---|\n| 1 | 2 |"
    )
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "<strong>bold</strong>" in out and "<code>x&lt;y</code>" in out
    assert out.count("<li>") == 2 and "<table>" in out and "<h3>Head</h3>" in out


def test_page_and_cards(paths: HubPaths) -> None:
    pick = curriculum.Pick(_roles()["a"], "C", "curriculum")
    pack = gen.build_pack(FakeChat(), "big", "small", pick, 3, lambda m: None)
    page = render.page(pack, "2026-11-19")
    assert page.count("<details") == 3 and "TL;DR" in page and "<svg" in page
    assert "Basics first" in page  # the primer comes before the questions
    assert page.index("Basics first") < page.index("Interview questions")
    cards = render.cards(pack, "2026-11-19")
    assert len(cards) == 5 and "1/5" in cards[0] and "basics" in cards[1]
    assert "question 3" in cards[4] and "5/5" in cards[4]
    assert len(render.card_texts(pack)) == 5
    assert reader.html(pack, "2026-11-19").count('class="card"') == 5


# ---------------------------------------------------------------- runner
class Screen:
    def __init__(self) -> None:
        self.shown: list[Path] = []
        self.restored = 0
        self.backups = 0
        self.ours = False

    def show(self, png: Path) -> None:
        self.shown.append(png)
        self.ours = True

    def restore(self, backup: Path) -> bool:
        self.restored += 1
        self.ours = False
        return True

    def is_ours(self, root: Path) -> bool:
        return self.ours

    def backup(self, f: Path) -> bool:
        self.backups += 1
        return True


def _pack(paths: HubPaths, day: str, cards: int = 3) -> Path:
    d = runner.packs_dir(paths) / f"{day}-topic"
    (d / "cards").mkdir(parents=True)
    (d / "pack.json").write_text(
        json.dumps({"concept": "topic", "title": "T", "questions": []})
    )
    for i in range(1, cards + 1):
        (d / "cards" / f"card-{i:02d}.png").write_bytes(b"png")
    return d


def _tick(
    paths: HubPaths, scr: Screen, now: dt.datetime, **kw: Any
) -> runner.TickResult:
    return runner.tick(
        paths,
        cfgmod.StudyConfig(),
        now,
        show=scr.show,
        restore=scr.restore,
        is_ours=scr.is_ours,
        backup=scr.backup,
        **kw,
    )


def test_tick_rotates_outside_quiet_and_restores_inside(paths: HubPaths) -> None:
    scr = Screen()
    assert _tick(paths, scr, EVENING).action == "no-pack"
    _pack(paths, "2026-11-19")
    first = _tick(paths, scr, EVENING)
    assert first.action == "shown" and first.new_pack and scr.backups == 1
    assert _tick(paths, scr, EVENING + dt.timedelta(minutes=4)).action == "kept"
    _tick(paths, scr, EVENING + dt.timedelta(minutes=10))
    assert [p.name for p in scr.shown] == ["card-01.png", "card-02.png"]
    assert scr.backups == 1  # the card on screen is ours: no second backup
    res = _tick(paths, scr, NOON + dt.timedelta(days=1))
    assert res.action == "restored" and scr.restored == 1
    assert _tick(paths, scr, NOON + dt.timedelta(days=1, minutes=10)).action == "quiet"


def test_next_day_pack_starts_at_first_card_and_morning_keeps_evening_pack(
    paths: HubPaths,
) -> None:
    scr = Screen()
    _pack(paths, "2026-11-19")
    _tick(paths, scr, EVENING)
    _tick(paths, scr, MORNING)  # still the 19th's pack
    assert runner.load_state(paths)["rotation"]["pack"] == "2026-11-19-topic"
    _pack(paths, "2026-11-20")
    res = _tick(paths, scr, dt.datetime(2026, 11, 20, 18, 5))
    assert res.new_pack and scr.shown[-1].name == "card-01.png"


def test_pause_restores_and_blocks(paths: HubPaths) -> None:
    scr = Screen()
    _pack(paths, "2026-11-19")
    _tick(paths, scr, EVENING)
    state = runner.load_state(paths)
    state["paused"] = True
    runner.save_state(paths, state)
    assert _tick(paths, scr, EVENING + dt.timedelta(minutes=20)).action == "restored"
    assert _tick(paths, scr, EVENING + dt.timedelta(minutes=40)).action == "paused"


def test_generation_window() -> None:
    cfg = cfgmod.StudyConfig()
    assert not runner.may_generate(cfg, NOON, {})
    assert runner.may_generate(cfg, dt.datetime(2026, 11, 19, 17, 20), {})
    assert runner.may_generate(cfg, EVENING, {})
    failed = {"last_error_at": (EVENING - dt.timedelta(minutes=5)).isoformat()}
    assert not runner.may_generate(cfg, EVENING, failed)


def test_generate_is_idempotent_and_records_history(paths: HubPaths) -> None:
    cfg = cfgmod.StudyConfig(roles=["backend-senior"], questions=3)
    roles = models.Roles("big", "small", "")
    logs: list[str] = []
    first = runner.generate(paths, cfg, roles, FakeChat(), None, EVENING, logs.append)
    assert first.created and (first.pack_dir / "index.html").is_file()
    assert any("no Chromium-based browser" in line for line in logs)
    again = runner.generate(paths, cfg, roles, FakeChat(), None, MORNING, logs.append)
    assert not again.created and again.pack_dir == first.pack_dir
    hist = runner.load_state(paths)["history"]
    assert (
        len(hist) == 1 and hist[0]["concept"] == "Consistent hashing and virtual nodes"
    )
    manual = runner.generate(
        paths,
        cfg,
        roles,
        FakeChat(),
        None,
        EVENING,
        logs.append,
        force=True,
        concept="Raft",
    )
    assert manual.concept == "Raft" and len(runner.load_state(paths)["history"]) == 1


def test_schedule_install_adds_one_job(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.schedule.model import load_jobs

    args = argparse.Namespace(study_command="schedule", action="install")
    assert study_cli.cmd_study(args, paths) == 0
    job = load_jobs(paths)["study"]
    assert job.every_minutes == 0 and job.on == [] and job.quiet_hours
    assert job.at == ["09:00", "11:00", "18:00", "19:00", "21:00"]
    assert job.steps[0].argv[-2:] == ["tick", "--scheduled"]
    assert "added job study" in capsys.readouterr().out


def test_backup_never_taken_while_a_card_shows(paths: HubPaths) -> None:
    scr = Screen()
    _pack(paths, "2026-11-19")
    _tick(paths, scr, EVENING)
    scr.ours = False  # System Events answered "missing value" for a moment
    _tick(paths, scr, EVENING + dt.timedelta(minutes=10))
    assert scr.backups == 1


# ---------------------------------------------------------------- notes
def _fake_embed(texts: list[str]) -> list[list[float]]:
    """Bag-of-letters vectors: texts sharing words score higher."""
    out = []
    for t in texts:
        v = [0.0] * 300
        for w in t.lower().split():
            v[hash(w) % 300] += 1.0
        out.append(v)
    return out


def test_html_text_and_heading_chunks() -> None:
    from workgraph.agents.study import kb

    assert "# Title" in kb.html_to_text("<h1>Title</h1><script>x()</script><p>Body</p>")
    pieces = list(
        kb.chunks(
            "# A\nintro text here that is long enough to keep it\n## B\n"
            + "word " * 800
        )
    )
    assert pieces[0][0] == "A" and all(h.startswith("A > B") for h, _ in pieces[1:])
    assert all(len(t) <= kb.CHUNK_CHARS for _, t in pieces)


def test_kb_build_is_incremental_and_search_ranks(
    paths: HubPaths, tmp_path: Path
) -> None:
    from workgraph.agents.study import kb

    notes = tmp_path / "notes"
    (notes / "daily-study").mkdir(parents=True)
    (notes / "a.md").write_text("# Hashing\nconsistent hashing ring virtual nodes " * 5)
    (notes / "b.md").write_text(
        "# Kafka\npartitions consumer groups offsets rebalancing " * 5
    )
    (notes / "daily-study" / "x.md").write_text("# Own output\nconsistent hashing " * 5)
    first = kb.build(
        paths, [notes], {notes / "daily-study"}, "e", _fake_embed, lambda m: None
    )
    assert first["files"] == 2 and first["embedded"] == 2
    again = kb.build(
        paths, [notes], {notes / "daily-study"}, "e", _fake_embed, lambda m: None
    )
    assert again["reused"] == 2 and again["embedded"] == 0
    hits = kb.search(paths, "consistent hashing virtual nodes", _fake_embed, k=2)
    assert Path(hits[0].file).name == "a.md" and hits[0].score > hits[1].score


def test_mermaid_export_for_every_kind() -> None:
    from workgraph.agents.study import mermaid

    assert mermaid.markdown(OUTLINE["diagram"]).startswith("```mermaid\nflowchart LR")
    seq = {
        "kind": "sequence",
        "actors": ["A b", "C"],
        "messages": [{"from": "A b", "to": "C", "label": "x"}],
    }
    assert "A_b->>C: x" in mermaid.markdown(seq)
    cls = {
        "kind": "class",
        "classes": [{"name": "Car", "fields": ["id"]}, {"name": "Vehicle"}],
        "relations": [{"from": "Car", "to": "Vehicle", "kind": "inherits"}],
    }
    out = mermaid.markdown(cls)
    assert "classDiagram" in out and "Vehicle <|-- Car" in out
    assert mermaid.markdown(OUTLINE["comparison"]).startswith("| Option | Use |")
    assert mermaid.markdown({"kind": "flow", "nodes": []}) == ""


def test_class_diagram_svg() -> None:
    cls = {
        "kind": "class",
        "classes": [{"name": "Lot", "methods": ["park()"]}, {"name": "Spot"}],
        "relations": [{"from": "Lot", "to": "Spot", "kind": "has"}],
    }
    out = diagram.render(cls)
    assert "<svg" in out and "Lot" in out and "park()" in out


def test_review_notes_maps_ids_to_files() -> None:
    pick = curriculum.Pick(_roles()["a"], "C", "curriculum")
    notes = [{"file": "/n/a.md", "name": "a.md", "heading": "H", "text": "old claim"}]

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        return json.dumps(
            {
                "gaps": [
                    {"id": "N1", "problem": "wrong", "fix": "right"},
                    {"id": "N9", "problem": "bad id", "fix": "x"},
                ]
            }
        )

    gaps = gen.review_notes(
        chat, "big", pick, {"key_points": ["p"], "questions": []}, notes
    )
    assert gaps == [
        {"file": "/n/a.md", "heading": "H", "problem": "wrong", "fix": "right"}
    ]


def test_note_fixes_need_the_reviewers_agreement() -> None:
    pick = curriculum.Pick(_roles()["a"], "C", "curriculum")
    notes = [{"file": "/n/a.md", "name": "a.md", "heading": "H", "text": "old"}]
    gaps = [
        {"file": "/n/a.md", "heading": "H", "problem": "real", "fix": "f1"},
        {"file": "/n/a.md", "heading": "H", "problem": "made up", "fix": "f2"},
    ]

    def judge(model: str, system: str, user: str, max_tokens: int) -> str:
        assert model == "small"
        return json.dumps({"verdicts": [{"n": 1, "valid": True}, {"n": 2}]})

    kept = gen.confirm_gaps(judge, "small", "big", pick, gaps, notes, lambda m: None)
    assert [g["problem"] for g in kept] == ["real"]

    def broken(model: str, system: str, user: str, max_tokens: int) -> str:
        return "no json"

    assert (
        gen.confirm_gaps(broken, "small", "big", pick, gaps, notes, lambda m: None)
        == []
    )


def test_notes_write_back_and_commit_only_own_files(tmp_path: Path) -> None:
    import subprocess

    from workgraph.agents.study import notes_out

    repo = tmp_path / "kb"
    repo.mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "config", "user.email", "t@example.com"], check=True)
    subprocess.run([*git, "config", "user.name", "t"], check=True)
    (repo / "mine.md").write_text("untouched work in progress")
    pick = curriculum.Pick(_roles()["a"], "C", "curriculum")
    pack = gen.build_pack(FakeChat(), "big", "small", pick, 3, lambda m: None)
    pack["notes"] = [{"file": str(repo / "mine.md"), "heading": "H", "score": 0.5}]
    pack["notes_review"] = [
        {"file": str(repo / "mine.md"), "heading": "H", "problem": "p", "fix": "f"}
    ]
    note = notes_out.write(pack, "2026-11-20", "c", repo, "daily-study")
    text = note.read_text()
    assert (
        "```mermaid" in text
        and "Gaps and fixes in your notes" in text
        and "(../mine.md)" in text
    )
    status = notes_out.commit(
        repo, [note, note.parent / "README.md"], "docs(study): c", push=False
    )
    assert status == "committed"
    tracked = subprocess.run(
        [*git, "ls-files"], capture_output=True, text=True
    ).stdout.split()
    assert tracked == ["daily-study/2026-11-20-c.md", "daily-study/README.md"]
    assert notes_out.commit(tmp_path, [], "x", push=False).startswith(
        ("not a git", "commit skipped")
    )


def _git(repo: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def _clone(remote: Path, dest: Path) -> Path:
    import subprocess

    subprocess.run(["git", "clone", "-q", str(remote), str(dest)], check=True)
    _git(dest, "config", "user.email", "t@example.com")
    _git(dest, "config", "user.name", "t")
    return dest


def _bare_with_seed(tmp_path: Path) -> Path:
    import subprocess

    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True
    )
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    _git(seed, "config", "user.email", "t@example.com")
    _git(seed, "config", "user.name", "t")
    (seed / "a.md").write_text("a")
    _git(seed, "add", "a.md")
    _git(seed, "commit", "-qm", "seed")
    _git(seed, "push", "-q", str(remote), "main")
    return remote


def test_notes_push_rebases_when_remote_moved(tmp_path: Path) -> None:
    from workgraph.agents.study import notes_out

    remote = _bare_with_seed(tmp_path)
    mine = _clone(remote, tmp_path / "mine")
    web = _clone(remote, tmp_path / "web")
    (web / "upload.md").write_text("uploaded on the web")
    _git(web, "add", "upload.md")
    _git(web, "commit", "-qm", "Add files via upload")
    _git(web, "push", "-q")
    (mine / "wip.md").write_text("uncommitted work stays")
    note = mine / "daily-study" / "2026-11-20-c.md"
    note.parent.mkdir()
    note.write_text("# C\n")
    status = notes_out.commit(mine, [note], "docs(study): c", push=True)
    assert status == "committed, pushed after rebase"
    log = _git(remote, "log", "--format=%s", "main").splitlines()
    assert log[:2] == ["docs(study): c", "Add files via upload"]
    assert (mine / "wip.md").read_text() == "uncommitted work stays"


def test_notes_push_skips_without_upstream(tmp_path: Path) -> None:
    from workgraph.agents.study import notes_out

    repo = tmp_path / "solo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    note = repo / "n.md"
    note.write_text("n")
    status = notes_out.commit(repo, [note], "docs(study): n", push=True)
    assert status == "committed, push skipped: branch has no upstream"


def test_config_notes_roundtrip(paths: HubPaths, tmp_path: Path) -> None:
    cfg = cfgmod.StudyConfig(notes_paths=[str(tmp_path)], notes_push=True)
    cfgmod.save(paths, cfg)
    again = cfgmod.load(paths)
    assert (
        again.notes_paths == [str(tmp_path)] and again.notes_push and again.notes_commit
    )
    assert cfgmod.notes_roots(again) == [tmp_path]
    with pytest.raises(ValueError):
        cfgmod.StudyConfig(notes_dir="../x").validate()


# ---------------------------------------------------- quiet days (weekdays only)
def test_quiet_hours_only_on_weekdays_by_default() -> None:
    import datetime as _dt

    from workgraph.agents.study.config import StudyConfig

    cfg = StudyConfig()
    fri_noon = _dt.datetime(2026, 11, 20, 12, 0)  # Friday
    sat_noon = _dt.datetime(2026, 11, 21, 12, 0)
    sun_noon = _dt.datetime(2026, 11, 22, 12, 0)
    mon_1030 = _dt.datetime(2026, 11, 23, 10, 30)
    mon_1800 = _dt.datetime(2026, 11, 23, 18, 0)
    assert cfg.in_quiet(fri_noon)
    assert not cfg.in_quiet(sat_noon)
    assert not cfg.in_quiet(sun_noon)
    assert not cfg.in_quiet(mon_1030)
    assert not cfg.in_quiet(mon_1800)


def test_quiet_days_parse_and_cross_midnight() -> None:
    import datetime as _dt

    import pytest as _pytest

    from workgraph.agents.study.config import StudyConfig, parse_days

    assert parse_days("mon-fri") == ["mon", "tue", "wed", "thu", "fri"]
    assert parse_days("Fri-Mon") == ["mon", "fri", "sat", "sun"]
    assert parse_days("all") == ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    assert parse_days("none") == []
    assert parse_days("monday,wed") == ["mon", "wed"]
    with _pytest.raises(ValueError):
        parse_days("funday")
    # a night window that starts Friday 23:00 still counts on Saturday 01:00
    cfg = StudyConfig(quiet_from="23:00", quiet_to="06:00", quiet_days=["fri"])
    assert cfg.in_quiet(_dt.datetime(2026, 11, 21, 1, 0))  # Sat 01:00
    assert not cfg.in_quiet(_dt.datetime(2026, 11, 22, 1, 0))  # Sun 01:00 (Sat night)


def test_quiet_days_round_trip(paths: HubPaths) -> None:
    from workgraph.agents.study import config as cfgmod

    cfgmod.save(paths, cfgmod.StudyConfig(quiet_days=["mon", "wed"]))
    assert cfgmod.load(paths).quiet_days == ["mon", "wed"]


def test_builtin_roles_cover_agentic_and_senior_fde(tmp_path: Path) -> None:
    from workgraph.agents import HubPaths
    from workgraph.agents.study.config import DEFAULT_ROLES
    from workgraph.agents.study.curriculum import load_roles

    roles = load_roles(HubPaths(tmp_path))
    agentic = roles["agentic-engineering"]
    assert agentic.title == "Agentic AI / Agentic Engineering"
    assert len(agentic.concepts) >= 20
    assert "Senior Forward Deployed Engineer" in roles["forward-deployed"].title
    assert "agentic-engineering" in DEFAULT_ROLES
    assert all(r in roles for r in DEFAULT_ROLES)


# ------------------------------------------- quiet-off override, lock, store
def test_quiet_off_until_skips_quiet_hours_then_expires(paths: HubPaths) -> None:
    cfg = cfgmod.StudyConfig(quiet_off_until="2026-11-20")
    fri_noon = dt.datetime(2026, 11, 20, 12, 0)
    assert not cfg.in_quiet(fri_noon)
    assert cfg.quiet_off(fri_noon)
    # the next weekday the override is gone without any action
    assert cfg.in_quiet(dt.datetime(2026, 11, 23, 12, 0))
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).quiet_off_until == "2026-11-20"
    assert "off_until" not in cfgmod.StudyConfig().to_json()["quiet"]
    with pytest.raises(ValueError):
        cfgmod.StudyConfig(quiet_off_until="tomorrow").validate()


def test_quiet_off_cli_values() -> None:
    today = dt.date(2026, 11, 20)
    assert study_cli._quiet_off_date("today", today) == "2026-11-20"
    assert study_cli._quiet_off_date("2026-11-22", today) == "2026-11-22"
    assert study_cli._quiet_off_date("clear", today) == ""
    with pytest.raises(ValueError):
        study_cli._quiet_off_date("2026-11-19", today)


def test_generation_lock_refuses_a_second_writer(paths: HubPaths) -> None:
    with (
        runner._generation_lock(paths),
        pytest.raises(runner.GenerationBusy),
        runner._generation_lock(paths),
    ):
        pass
    with runner._generation_lock(paths):  # freed after the first writer ends
        pass


def test_is_ours_reads_store_when_system_events_says_missing(tmp_path: Path) -> None:
    import plistlib
    import subprocess

    from workgraph.agents.study import wallpaper

    cards = tmp_path / "packs"
    png = cards / "d" / "cards" / "card 01.png"
    inner = plistlib.dumps(
        {"url": {"relative": "file://" + str(png).replace(" ", "%20")}}
    )
    store = tmp_path / "Index.plist"
    store.write_bytes(plistlib.dumps({"AllSpacesAndDisplays": {"Config": inner}}))

    def missing(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "", "")  # helper: no picture URL

    assert wallpaper.store_pictures(store) == [str(png)]
    assert wallpaper.is_ours(cards, missing, store)
    other = tmp_path / "Other.plist"
    other.write_bytes(
        plistlib.dumps({"x": plistlib.dumps({"u": "file:///Pictures/me.heic"})})
    )
    assert not wallpaper.is_ours(cards, missing, other)
    assert wallpaper.store_pictures(tmp_path / "none.plist") == []


# ------------------------------------------------ killed runs resume, detached
def test_build_pack_saves_after_each_answer_and_resumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pick = curriculum.Pick(
        curriculum.Role("a", "A", "fa", ("A1",)), "Raft", "curriculum"
    )
    outline = {"title": "Raft", "questions": [{"q": "Q1"}, {"q": "Q2"}, {"q": "Q3"}]}
    calls: list[str] = []
    monkeypatch.setattr(gen, "outline", lambda *a: calls.append("outline") or outline)

    def fake_answer(chat, w, r, pick, q, log, extra, context="", passages=None):  # type: ignore[no-untyped-def]
        if q["q"] == "Q3" and "die" in calls:
            raise KeyboardInterrupt  # the run is killed during answer 3
        calls.append(q["q"])
        return {"q": q["q"], "a": "ok"}

    monkeypatch.setattr(gen, "answer", fake_answer)
    saves: list[dict[str, Any]] = []
    calls.append("die")
    with pytest.raises(KeyboardInterrupt):
        gen.build_pack(
            None,  # type: ignore[arg-type]
            "w",
            "r",
            pick,
            3,
            lambda m: None,
            save=saves.append,
            with_primer=False,
        )
    last = json.loads(json.dumps(saves[-1]))
    assert [a["q"] for a in last["answers"]] == ["Q1", "Q2"]
    calls.clear()
    pack = gen.build_pack(
        None,  # type: ignore[arg-type]
        "w",
        "r",
        pick,
        3,
        lambda m: None,
        saved=last,
        with_primer=False,
    )
    assert calls == ["Q3"]  # no new outline, Q1/Q2 kept
    assert [a["q"] for a in pack["questions"]] == ["Q1", "Q2", "Q3"]


def test_partial_round_trip_and_generation_running(paths: HubPaths) -> None:
    day = dt.date(2026, 11, 20)
    assert runner.load_partial(paths, day) is None
    runner.save_partial(paths, day, {"concept": "Raft", "role": "lld", "answers": []})
    got = runner.load_partial(paths, day)
    assert got and got["concept"] == "Raft" and got["source"] == "curriculum"
    assert runner.load_partial(paths, dt.date(2026, 11, 21)) is None
    runner.clear_partials(paths)
    assert runner.load_partial(paths, day) is None
    assert not runner.generation_running(paths)
    with runner._generation_lock(paths):
        assert runner.generation_running(paths)


def test_background_start_is_detached_and_logs(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import background

    seen: dict[str, Any] = {}

    class FakePopen:
        def __init__(self, argv: list[str], **kw: Any) -> None:
            seen.update(argv=argv, **kw)
            self.pid = 99

    log = background.log_path(paths)
    log.parent.mkdir(parents=True)
    log.write_bytes(b"x" * (background.LOG_MAX_BYTES + 1))
    got = background.start(paths, True, "Raft", popen=FakePopen)  # type: ignore[arg-type]
    assert got.pid == 99 and got.log == log
    assert seen["start_new_session"] is True
    assert seen["env"]["WORKGRAPH_HUB_HOME"] == str(paths.home)
    assert seen["argv"][-5:] == ["--wait", "--show", "--force", "--concept", "Raft"]
    assert seen["argv"][1:3] == ["-m", "workgraph"]
    assert log.with_suffix(".log.1").stat().st_size > background.LOG_MAX_BYTES
    assert log.stat().st_size < 100


def test_a_concept_that_keeps_failing_is_written_again_not_skipped(
    paths: HubPaths,
) -> None:
    """heal.py: same concept and role, its saved progress dropped."""
    cfg = cfgmod.StudyConfig(roles=["backend-senior"], questions=3)
    roles = models.Roles("big", "small", "")
    day = cfg.study_day(EVENING)
    first = "Consistent hashing and virtual nodes"
    runner.save_partial(
        paths, day, {"concept": first, "role": "backend-senior", "source": "curriculum",
                     "sources": [], "started": day.isoformat(),
                     "outline": {"title": "broken", "questions": "not a list"}},
    )  # fmt: skip
    logs: list[str] = []
    got = runner.generate(
        paths, cfg, roles, FakeChat(), None, EVENING, logs.append,
        restart=frozenset({first.lower()}),
    )  # fmt: skip
    assert got.created and got.concept == first
    assert any("again from scratch" in line for line in logs)
    hist = runner.load_state(paths)["history"]
    assert [h["concept"] for h in hist] == [first]
