# SPDX-License-Identifier: Apache-2.0
"""Reviewer panel, self-tuning roles, auto-applied note fixes and the
principal / bar-raiser roles (ADR-0077 §11). No real model."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import curriculum, fixes, improve, models, runner
from workgraph.agents.study import generate as gen

GB = 1 << 30
INSTALLED = [
    {"name": "gpt-oss:20b", "size": 13 * GB},
    {"name": "gemma4:12b", "size": 8 * GB},
    {"name": "qwen3.5:9b", "size": 7 * GB},
    {"name": "granite3.3:8b", "size": 5 * GB},
    {"name": "gpt-oss:7b", "size": 4 * GB},
    {"name": "qwen3-embedding:0.6b", "size": GB},
    {"name": "qwen2.5-coder:1.5b-base", "size": GB},
]


def _quiet(_: str) -> None:
    return None


# ------------------------------------------------------------------ panel
def test_panel_puts_other_families_first_and_limits_its_size() -> None:
    two = models.pick(INSTALLED, {}, size=2)
    # the largest other-family model judges and therefore does not review
    assert (two.writer, two.judge) == ("gpt-oss:20b", "gemma4:12b")
    assert two.panel == ("qwen3.5:9b", "granite3.3:8b")
    every = models.pick(INSTALLED, {}, size=0)
    # the writer's own family comes last; base and embed models never review
    assert every.panel == ("qwen3.5:9b", "granite3.3:8b", "gpt-oss:7b")
    assert every.reviewers == every.panel
    assert every.reviewers.judge == "gemma4:12b" and every.reviewers.first == 2


def test_configured_reviewer_leads_the_panel() -> None:
    roles = models.pick(INSTALLED, {"reviewer": "granite3.3:8b"}, size=2)
    assert roles.panel == ("granite3.3:8b", "qwen3.5:9b")


def test_unreliable_reviewer_is_benched_until_nothing_else_is_left() -> None:
    bad = {"answers": 12, "confirmed": 3, "rejected": 9, "open": 0}
    few = {"answers": 4, "confirmed": 0, "rejected": 9, "open": 0}  # too little data
    roles = models.pick(INSTALLED, {}, {"gemma4:12b": bad, "qwen3.5:9b": few}, size=2)
    assert roles.benched == ("gemma4:12b",)
    assert roles.panel == ("qwen3.5:9b", "granite3.3:8b")
    only = [INSTALLED[0], INSTALLED[1]]
    alone = models.pick(only, {}, {"gemma4:12b": bad}, size=2)
    assert alone.panel == ("gemma4:12b",)  # benched, but the only reviewer left
    assert models.rejected_share({}) == 0.0


def test_single_model_reviews_itself_as_before() -> None:
    roles = models.pick([INSTALLED[0]], {}, size=2)
    assert roles.panel == ("gpt-oss:20b",) and roles.reviewer == "gpt-oss:20b"


# ------------------------------------------------------------------ check
class PanelChat:
    """Reviewer A claims X; reviewer B claims X (same words) and Y. Judge
    (writer) accepts only X. The revision fixes X."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        self.calls.append((model, user))
        if "Another reviewer says" in user:
            answer = user.split("<<<", 1)[1].split(">>>", 1)[0]
            verdicts = [{"n": 1, "valid": "Fixed answer" not in answer}]
            if "2. " in user:
                verdicts.append({"n": 2, "valid": False})
            return json.dumps({"verdicts": verdicts})
        if "check an interview answer" in user:
            fixed = "Fixed answer" in user
            if model == "A":
                issues = [] if fixed else ["X is wrong"]
            else:
                issues = [] if fixed else ["x is wrong", "Y is missing"]
            return json.dumps({"ok": not issues, "issues": issues, "tldr": "Short."})
        if "A reviewer found these problems" in user:
            return "Fixed answer " + "words " * 60
        return "Draft answer"


def test_panel_merges_claims_and_scores_each_reviewer() -> None:
    chat = PanelChat()
    res = gen.check_answer(chat, "W", ["A", "B", "A"], "sys", "Q?", "Draft", _quiet)
    c = res["check"]
    assert c["reviewers"] == ["A", "B"]  # duplicates dropped, order kept
    assert c["confirmed"] == ["X is wrong"] and c["rejected"] == ["Y is missing"]
    assert c["by_reviewer"] == {
        "A": {"confirmed": 1, "rejected": 0},
        "B": {"confirmed": 1, "rejected": 1},
    }
    assert res["revised"] and c["status"] == "fixed"
    # one judge call per round with the merged claims; the revision is judged
    # on the error it was asked to fix (it has no fresh claims)
    judge_calls = [u for m, u in chat.calls if "Another reviewer says" in u]
    assert len(judge_calls) == 2 and "Fixed answer" in judge_calls[1]
    assert "checked by A, B and W, judge not proven" in gen.check_label(
        {"check": {**c, "status": "verified"}}
    )


def test_panel_with_no_usable_reply_leaves_the_answer_unchecked() -> None:
    res = gen.check_answer(
        lambda *a: "not json", "W", ["A", "B"], "s", "Q", "Draft", _quiet
    )
    assert res["check"]["status"] == "unchecked" and res["_keep_draft"]


def test_note_fixes_need_every_panel_model() -> None:
    pick = curriculum.Pick(curriculum.load_roles(HubPaths(Path("/nowhere")))["lld"],
                           "C", "curriculum")  # fmt: skip
    notes = [{"file": "/n/a.md", "name": "a.md", "heading": "H", "text": "old"}]
    gaps = [
        {"file": "/n/a.md", "heading": "H", "problem": "p1", "fix": "f1"},
        {"file": "/n/a.md", "heading": "H", "problem": "p2", "fix": "f2"},
    ]
    seen: list[str] = []

    def judge(model: str, system: str, user: str, max_tokens: int) -> str:
        seen.append(model)
        if model == "A":  # A accepts both
            return json.dumps({"verdicts": [{"n": 1, "valid": True},
                                            {"n": 2, "valid": True}]})  # fmt: skip
        # B sees only what A kept and accepts the first
        return json.dumps({"verdicts": [{"n": 1, "valid": True}]})

    kept = gen.confirm_gaps(judge, ["A", "W", "B"], "W", pick, gaps, notes, _quiet)
    assert [g["problem"] for g in kept] == ["p1"]
    assert seen == ["A", "B"]  # the writer never judges its own gaps


# ------------------------------------------------------------------ ledger
def test_ledger_has_one_row_per_reviewer(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    q = {
        "q": "Q",
        "check": {
            "status": "fixed",
            "reviewer": "A",
            "reviewers": ["A", "B"],
            "confirmed": ["x"],
            "rejected": ["y"],
            "by_reviewer": {
                "A": {"confirmed": 1, "rejected": 0},
                "B": {"confirmed": 1, "rejected": 1},
            },
        },
    }
    improve.record(paths, "p", q, "W", "generate")
    old = {"q": "old", "check": {"reviewer": "C", "rejected": ["z"]}}
    improve.record(paths, "p", old, "W", "x")
    st = improve.stats(paths)
    assert st["A"] == {"answers": 1, "confirmed": 1, "rejected": 0, "open": 0}
    assert st["B"]["rejected"] == 1 and st["C"]["rejected"] == 1


def test_recheck_uses_only_reviewers_new_to_the_answer() -> None:
    check = {"reviewer": "A", "tried": ["A"], "version": 2, "status": "verified"}
    q = {"q": "Q", "answer_md": "A", "check": check}
    assert improve.needs_check(q, ["A", "B"]) and not improve.needs_check(q, ["A"])
    used: list[str] = []

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        used.append(model)
        if "check an interview answer" in user:
            return json.dumps({"ok": True, "issues": [], "tldr": "T."})
        return ""

    pack: dict[str, Any] = {"questions": [q]}
    improve.recheck(pack, 0, chat, "W", ["A", "B"], "focus", _quiet)
    assert used == ["B"]
    assert pack["questions"][0]["check"]["tried"] == ["A", "B"]
    assert not improve.needs_check(pack["questions"][0], ["A", "B"])


# ------------------------------------------------------------------ config
def test_config_round_trips_panel_size_and_auto_fixes(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    cfg = cfgmod.StudyConfig(reviewers=0, fixes_auto=True)
    cfgmod.save(paths, cfg)
    back = cfgmod.load(paths)
    assert back.reviewers == 0 and back.fixes_auto is True
    assert cfgmod.StudyConfig().reviewers == 2 and not cfgmod.StudyConfig().fixes_auto
    with pytest.raises(ValueError, match="reviewers"):
        cfgmod.StudyConfig(reviewers=9).validate()


# ------------------------------------------------------------------ roles
def test_principal_and_bar_raiser_roles_exist(tmp_path: Path) -> None:
    roles = curriculum.load_roles(HubPaths(tmp_path))
    assert "Principal Engineer" in roles["principal-engineer"].title
    assert "Bar Raiser" in roles["bar-raiser"].title
    assert len(roles["principal-engineer"].concepts) >= 15
    assert len(roles["bar-raiser"].concepts) >= 15
    assert gen.hint_for(roles["bar-raiser"].focus) == gen.STAR_HINT
    assert gen.hint_for(roles["lld"].focus) == gen.CLASS_HINT
    assert gen.hint_for(roles["principal-engineer"].focus) == ""


# ------------------------------------------------------------------ auto-apply
def test_generate_applies_agreed_note_fixes_when_auto_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)

    def fake_build(chat, writer, reviewer, pick, n, log, notes, **kw):  # type: ignore[no-untyped-def]
        assert reviewer == ("r1", "r2")  # the whole panel checks the answers
        return {"title": "Raft", "questions": [], "notes_review": [{"x": 1}]}

    applied: list[list[str]] = []
    monkeypatch.setattr(gen, "build_pack", fake_build)
    monkeypatch.setattr(fixes, "stage", lambda *a: [{"id": "abcd1234"}])
    monkeypatch.setattr(runner, "render_pack", lambda *a: [])

    def fake_apply(p: HubPaths, c: Any, ids: list[str], log: Any) -> list[str]:
        applied.append(ids)
        return ids

    monkeypatch.setattr(runner, "apply_fixes", fake_apply)
    roles = models.Roles("w", "r1", "e", (), ("r1", "r2"))
    cfg = cfgmod.StudyConfig(roles=["lld"], prefer_weak=False, fixes_auto=True)
    evening = dt.datetime(2026, 11, 21, 20, 0)
    res = runner.generate(paths, cfg, roles, lambda *a: "", None, evening, _quiet,
                          concept="Raft")  # fmt: skip
    pack: dict[str, Any] = json.loads((res.pack_dir / "pack.json").read_text())
    assert applied == [["abcd1234"]] and pack["fixes_applied"] == ["abcd1234"]
