# SPDX-License-Identifier: Apache-2.0
"""The Socratic tutor (ADR-0094): tutor.py, cli_tutor.py and its place in the
daily session and the pack's core."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from workgraph.agents import HubPaths
from workgraph.agents.study import cli_tutor, learn, mastery, runner, session, tutor
from workgraph.agents.study import understand as und

DAY = dt.date(2026, 12, 2)
CORE = {
    "big_idea": "One leader orders every write, so all copies agree.",
    "problem": "Three servers each accept writes and their copies drift apart.",
    "naive": "Let every server accept writes and copy them to the others.",
    "breaks": "Two servers accept conflicting writes at the same moment and "
    "nobody knows which one wins.",
    "fix": "Elect a single leader by majority vote; only the leader orders writes.",
    "analogy": "A meeting where only the chair writes the minutes.",
    "analogy_limit": "A chair can be replaced mid-meeting; minutes cannot fork.",
    "keep": [
        "A majority vote picks one leader, so two leaders cannot both win.",
        "Writes go through the leader, so every copy sees one order.",
        "A write counts once a majority stores it, so it survives a crash.",
    ],
    "explain_back": "Why does Raft need a majority and not just any server?",
}


def _pack(paths: HubPaths, name: str, concept: str, core: Any = CORE) -> Path:
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True)
    pack = {
        "schema_version": 2,
        "concept": concept,
        "title": concept,
        "role": "backend-senior",
        "understand": core,
        "questions": [],
        "primer": {
            "q": "basics",
            "tldr": "Consensus keeps copies in agreement.",
            "answer_md": "Raft elects a leader by majority vote.",
        },
    }
    (d / "pack.json").write_text(json.dumps(pack), encoding="utf-8")
    return d


class Chat:
    """A fake local model: answers by which prompt it gets."""

    def __init__(self, turns: list[dict[str, str]], questions: Any = None) -> None:
        self.turns = list(turns)
        self.questions = questions
        self.calls: list[str] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        if "Write one question per stage" in user:
            self.calls.append("questions")
            if self.questions is None:
                return "not json"
            return json.dumps(self.questions)
        if "Candidate's answer" in user:
            self.calls.append("grade")
            return json.dumps(
                {
                    "score": 8,
                    "good": ["majority"],
                    "missed": [],
                    "misconception": "",
                    "feedback": "Solid.",
                }
            )
        self.calls.append("turn")
        if self.turns:
            return json.dumps(self.turns.pop(0))
        return json.dumps({"verdict": "got", "misconception": "", "hint": ""})


def _io(answers: list[str]) -> tuple[Any, Any, list[str]]:
    out: list[str] = []
    left = list(answers)
    return (lambda prompt: left.pop(0) if left else ""), out.append, out


def _topic(tmp_path: Path) -> tuple[HubPaths, tutor.Topic]:
    paths = HubPaths(tmp_path)
    t = tutor.topic_of(_pack(paths, "2026-12-02-raft", "Raft consensus"))
    assert t is not None
    return paths, t


# ------------------------------------------------------------------- finding
def test_find_uses_latest_pack_or_the_newest_matching_concept(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    old = _pack(paths, "2026-11-01-raft", "Raft consensus")
    new = _pack(paths, "2026-12-01-raft", "Raft consensus")
    other = _pack(paths, "2026-12-02-cache", "Cache stampede")
    packs = runner.packs_dir(paths)
    assert tutor.find(packs, "", other).pack == other.name  # type: ignore[union-attr]
    got = tutor.find(packs, "RAFT", None)
    assert got is not None and got.pack == new.name != old.name
    assert got.primer == "Raft elects a leader by majority vote."
    assert tutor.find(packs, "paxos", None) is None


def test_pack_without_a_core_is_never_tutored(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    d = _pack(paths, "2026-12-02-x", "Old concept", core={})
    assert tutor.topic_of(d) is None
    assert tutor.find(runner.packs_dir(paths), "old concept", None) is None


# ----------------------------------------------------------------- grounding
def test_leaks_catches_a_hint_that_gives_the_answer_away() -> None:
    target = CORE["fix"]
    assert tutor.leaks("Elect a single leader by majority vote to order", target)
    assert not tutor.leaks("What must stay true when two servers disagree?", target)
    assert not tutor.leaks("anything", "too short")


def test_questions_fall_back_per_stage_and_drop_leaking_ones(tmp_path: Path) -> None:
    _, t = _topic(tmp_path)
    assert tutor.questions(Chat([]), "m", t) == {
        s: tutor.FALLBACK_Q[s].format(c="Raft consensus") for s in tutor.STAGES
    }
    good = {s: f"Question for {s}: what would you reason here?" for s in tutor.STAGES}
    good["fix"] = "Elect a single leader by majority vote; only the leader orders?"
    got = tutor.questions(Chat([], good), "m", t)
    assert got["problem"] == good["problem"]
    assert got["fix"] == tutor.FALLBACK_Q["fix"].format(c="Raft consensus")


def test_sources_hold_checked_text_and_notes_not_the_tutor_pointer(
    tmp_path: Path,
) -> None:
    _, t = _topic(tmp_path)
    t.notes = [{"name": "raft.md", "heading": "Terms", "text": "Terms number votes."}]
    src = t.sources()
    assert CORE["breaks"] in src and "Terms number votes." in src
    assert "majority vote" in src and und.TUTOR_LINE not in src
    assert und.TUTOR_LINE in und.markdown(CORE)  # the page and notes get it


# ------------------------------------------------------------------- stages
def test_stage_first_try(tmp_path: Path) -> None:
    _, t = _topic(tmp_path)
    ask, say, _ = _io(["They drift because each accepts writes"])
    r = tutor.stage(Chat([]), "m", t, "problem", "Q?", ask, say)
    assert r == {
        "stage": "problem",
        "tries": 1,
        "result": "first",
        "misconceptions": [],
    }


def test_stage_hints_then_credits_a_worked_out_answer(tmp_path: Path) -> None:
    _, t = _topic(tmp_path)
    chat = Chat(
        [
            {
                "verdict": "wrong",
                "misconception": "faster disks fix it",
                "hint": "What if two servers write at the same moment?",
            },
            {"verdict": "got", "misconception": "", "hint": ""},
        ]
    )
    ask, say, out = _io(["buy faster disks", "two writers conflict"])
    r = tutor.stage(chat, "m", t, "breaks", "Q?", ask, say)
    assert r["result"] == "hinted" and r["tries"] == 2
    assert r["misconceptions"] == ["faster disks fix it"]
    assert any("two servers write" in line for line in out)


def test_stuck_learner_gets_the_checked_text_and_leaky_hints_are_replaced(
    tmp_path: Path,
) -> None:
    _, t = _topic(tmp_path)
    hint = "Elect a single leader by majority vote; only the leader orders"
    leak = {"verdict": "wrong", "misconception": "", "hint": hint}
    ask, say, out = _io(["a", "b", "c"])
    r = tutor.stage(Chat([leak, leak, leak]), "m", t, "fix", "Q?", ask, say)
    assert r["result"] == "revealed" and r["tries"] == 3
    hints = [line for line in out if "Hint:" in line]
    assert hints and all(tutor.NUDGE["fix"] in h for h in hints)
    assert out[-1] == f"  The checked answer: {CORE['fix']}"


def test_skip_reveals_without_a_model_call(tmp_path: Path) -> None:
    _, t = _topic(tmp_path)
    chat = Chat([])
    ask, say, _ = _io(["skip"])
    r = tutor.stage(chat, "m", t, "naive", "Q?", ask, say)
    assert r["result"] == "revealed" and chat.calls == []


def test_score_mixes_stage_points_with_explain_back() -> None:
    st = [
        {"result": "first"},
        {"result": "hinted"},
        {"result": "revealed"},
        {"result": "first"},
    ]
    assert tutor.score(st, None) == 6.2
    assert tutor.score(st, 8.0) == 7.1
    assert tutor.score([], 4.0) == 4.0


# ------------------------------------------------------------------ the run
def test_run_records_mastery_revisit_log_and_transcript(tmp_path: Path) -> None:
    paths, t = _topic(tmp_path)
    chat = Chat(
        [
            {
                "verdict": "wrong",
                "misconception": "any server can order writes",
                "hint": "What if two order at once?",
            }
        ]
    )
    answers = [
        "copies drift",
        "writers conflict",
        "accept everywhere",
        "two writers race",
        "one leader by vote",
        "same under 10x load",
        "a majority picks one leader",
    ]
    ask, say, _ = _io(answers)
    row = cli_tutor.run(paths, chat, "m", t, ask, say, DAY)
    assert [s["result"] for s in row["stages"]] == [
        "hinted",
        "first",
        "first",
        "first",
        "first",
    ]
    assert row["explain"] == 8 and row["score"] == 8.5
    assert row["misconceptions"] == ["any server can order writes"]
    assert mastery.get(paths, "Raft consensus")["n"] == 1  # type: ignore[index]
    logged = json.loads(tutor.log_path(paths).read_text().splitlines()[0])
    assert logged["pack"] == t.pack
    assert tutor.done_today(paths, t.pack, dt.date.today())
    transcript = (tutor.log_path(paths).parent / "tutor").glob("*.md")
    text = next(transcript).read_text()
    assert "> a majority picks one leader" in text and "Taught from" in text


def test_weak_run_queues_a_revisit_pack(tmp_path: Path, monkeypatch: Any) -> None:
    paths, t = _topic(tmp_path)
    seen: list[tuple[str, float, str]] = []

    def note(p: Any, key: str, s: float, m: str, d: Any) -> bool:
        seen.append((key, s, m))
        return True

    monkeypatch.setattr(learn, "note_weak", note)
    wrong = {"verdict": "wrong", "misconception": "faster disks fix it", "hint": "?"}
    ask, say, _ = _io(["x"] * 3)
    row = cli_tutor.run(paths, Chat([wrong] * 3), "m", t, ask, say, DAY, stages=1)
    assert row["score"] == 0
    assert seen == [(f"{t.pack}#tutor", 0.0, "faster disks fix it")]


def test_input_ending_at_once_records_nothing(tmp_path: Path) -> None:
    paths, t = _topic(tmp_path)
    ask, say, out = _io([])
    assert cli_tutor.run(paths, Chat([]), "m", t, ask, say, DAY) == {}
    assert not tutor.log_path(paths).exists()
    assert "\nstopped" in out


def test_pick_model_prefers_a_proven_judge() -> None:
    r = SimpleNamespace(writer="w", judge="j", judge_proven=True)
    assert cli_tutor.pick_model(r) == "j"
    assert (
        cli_tutor.pick_model(SimpleNamespace(writer="w", judge="j", judge_proven=False))
        == "w"
    )


# ----------------------------------------------------------- daily session
def test_session_opens_with_the_tutor_only_when_given() -> None:
    assert session.plan([], {}, False, True) == [
        {
            "step": "recall",
            "what": "one due question, graded",
            "command": "study today -n 1",
        }
    ]
    steps = session.plan([], {}, False, True, tutor_line="reason out 'Raft'")
    assert [s["step"] for s in steps] == ["tutor", "recall"]
    assert steps[0]["command"] == "study tutor"
    assert session.MINUTES["tutor"] == 10


def test_tutor_line_until_the_pack_was_tutored_today(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)  # an old pack: the study day may lag the date
    t = tutor.topic_of(_pack(paths, "2026-01-01-raft", "Raft consensus"))
    assert t is not None
    today = dt.date.today()
    line = session.tutor_line(paths, today)
    assert "Raft consensus" in line
    row = {"at": f"{today.isoformat()}T09:00:00", "pack": t.pack}
    tutor.log_path(paths).parent.mkdir(parents=True, exist_ok=True)
    tutor.log_path(paths).write_text(json.dumps(row) + "\n")
    assert session.tutor_line(paths, today) == ""
    assert session.tutor_line(HubPaths(tmp_path / "empty"), today) == ""


def test_only_a_wrong_answer_carries_a_misconception(tmp_path: Path) -> None:
    _, t = _topic(tmp_path)
    partial = {
        "verdict": "partial",
        "misconception": "missing alert noise",
        "hint": "?",
    }
    v = tutor.judge(Chat([partial]), "m", t, "problem", "Q?", "answer", [])
    assert v["verdict"] == "partial" and v["misconception"] == ""
    prompt_has = Chat([partial])
    tutor.judge(prompt_has, "m", t, "problem", "Q?", "answer", [])
    assert prompt_has.calls == ["turn"]


def test_turn_prompt_accepts_other_examples() -> None:
    assert "Never require its specific numbers" in tutor.TURN


def test_naive_stage_tells_the_judge_a_flawed_first_try_is_right(
    tmp_path: Path,
) -> None:
    _, t = _topic(tmp_path)
    chat = Chat([{"verdict": "got", "misconception": "", "hint": ""}])
    seen: list[str] = []

    def spy(model: str, system: str, user: str, max_tokens: int) -> str:
        seen.append(user)
        return chat(model, system, user, max_tokens)

    tutor.judge(spy, "m", t, "naive", "Q?", "copy writes everywhere", [])
    assert "never a misconception" in seen[0]
    assert set(tutor.EXPECT) == set(tutor.STAGES)
