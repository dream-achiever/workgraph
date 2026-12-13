# SPDX-License-Identifier: Apache-2.0
"""Study generation and checking survive bad model replies, failed calls and
odd files: each test reproduces one way the feature used to break."""

from __future__ import annotations

import array
import gzip
import http.client
import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import (
    check,
    claims,
    evals,
    feeds,
    fixes,
    flags,
    improve,
    kb,
    llm,
    notes_out,
    quiz,
    refs,
    rubric,
    sanity,
    sources,
)
from workgraph.agents.study import generate as gen
from workgraph.agents.study.cli import _RuntimeChat
from workgraph.agents.study.config import study_dir
from workgraph.agents.study.curriculum import Pick, Role

PICK = Pick(Role("r", "Engineer", "systems", ("Raft",)), "Raft", "manual")
ANSWER = "Raft elects a leader by majority vote so two leaders never commit. " * 4


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    return HubPaths(tmp_path)


def _quiet(_: str) -> None:
    return None


def _timeout(*_: Any, **__: Any) -> str:
    raise RuntimeError("/api/chat: timed out")


# ------------------------------------------------------- 1, 2: failed re-check
def test_failed_recheck_keeps_a_disputed_verdict() -> None:
    old = {
        "status": "disputed",
        "open": ["It needs all nodes, not a majority"],
        "version": check.CHECK_VERSION,
        "tried": ["A"],
        "reviewers": ["A"],
    }
    q = {"q": "How does Raft elect?", "answer_md": ANSWER, "check": dict(old)}
    pack: dict[str, Any] = {"questions": [q]}
    improve.recheck(pack, 0, lambda *a: "not json at all", "W", ["B"], "f", _quiet)
    got = pack["questions"][0]["check"]
    assert got["status"] == "disputed" and got["open"] == old["open"]
    assert got["tried"] == ["A", "B"] and got["judged"] is False
    assert not check.reviewable(pack["questions"][0])


def test_flag_stays_open_when_nothing_was_judged(
    paths: HubPaths, tmp_path: Path
) -> None:
    q = {
        "q": "Q",
        "flag": {"status": "open", "note": "wrong"},
        "check": {"status": "disputed", "judged": False, "confirmed": []},
    }
    assert flags.resolve(paths, "2026-11-22-a#1", q, "A.", []) == ""
    assert q["flag"]["status"] == "open"


# ------------------------------------------- 3: a timeout skips, never aborts
def test_one_reviewer_timing_out_does_not_abort_the_check() -> None:
    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        if model == "slow":
            raise RuntimeError("/api/chat: timed out")
        if "check an interview answer" in user:
            return json.dumps({"ok": True, "issues": [], "tldr": "Majority vote."})
        return json.dumps({"verdicts": [], "claims": [], "points": []})

    res = check.check_answer(chat, "W", ["slow", "ok"], "sys", "Q", ANSWER, _quiet)
    assert res["check"]["reviewers"] == ["ok"]


def test_model_errors_are_skips_in_judge_claims_rubric_and_notes() -> None:
    assert check._review(_timeout, "r", "Q", "A", _quiet) is None
    assert check.confirm(_timeout, "j", "Q", "A", ["x"], _quiet) is None
    assert claims.judge(_timeout, "j", "Q", ["A claim here."], "", _quiet) is None
    assert rubric.score(_timeout, "j", "Q", "A", ["p"], _quiet) is None
    notes = [{"file": "/n.md", "name": "n.md", "heading": "H", "text": "t"}]
    assert gen.review_notes(_timeout, "w", PICK, {}, notes) == []


def test_a_failed_revision_keeps_the_earlier_answer() -> None:
    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        if model == "W":
            raise RuntimeError("/api/chat: timed out")
        if "check an interview answer" in user:
            return json.dumps({"ok": False, "issues": ["It needs all nodes."]})
        if "verdicts" in user or "judge" in system:
            return json.dumps({"verdicts": [{"n": 1, "valid": True}]})
        return json.dumps({"claims": [], "points": []})

    res = check.check_answer(chat, "W", ["R"], "sys", "Q", ANSWER, _quiet)
    assert res["_keep_draft"] is True and res["check"]["status"] == "disputed"


def test_grader_failure_is_a_runtime_error_not_a_crash() -> None:
    with pytest.raises(RuntimeError, match="no usable reply"):
        quiz.grade(lambda *a: "prose only", "g", "Q", "ref", "my answer")


# ------------------------------------------------ 4: strings are not split
def test_string_fields_are_one_item_not_characters() -> None:
    assert llm.strs("Raft needs a majority") == ["Raft needs a majority"]
    assert llm.strs(None) == [] and llm.strs(3) == [] and llm.strs(["a", ""]) == ["a"]
    assert check._issues({"ok": False, "issues": "Raft needs a majority"}) == [
        "Raft needs a majority"
    ]

    def grade_chat(*_: Any) -> str:
        return json.dumps({"score": 4, "good": "explained", "missed": "the quorum"})

    v = quiz.grade(grade_chat, "g", "Q", "ref", "mine")
    assert v["good"] == ["explained"] and v["missed"] == ["the quorum"]


# --------------------------------------------------- 5: non-string question
def test_outline_drops_questions_whose_text_is_not_a_string() -> None:
    reply = {
        "title": "Raft",
        "questions": [{"q": 1}, {"q": "Why?", "level": "basic"},
                      {"q": "How?"}, {"q": "When?"}],
    }  # fmt: skip
    data = gen.outline(lambda *a: json.dumps(reply), "w", PICK, 5)
    assert [q["q"] for q in data["questions"]] == ["Why?", "How?", "When?"]


# ------------------------------------------- 6: empty or cut-off writer reply
def test_unclosed_think_is_dropped_before_json_and_answers() -> None:
    assert llm.strip_think('<think>maybe {"title": "draft"} hmm') == ""
    assert llm.split_answer("Lead text</think>The answer.")[0] == "The answer."
    with pytest.raises(ValueError):
        llm.parse_json('<think>{"title": "draft"}')


def test_empty_writer_reply_is_retried_then_refused() -> None:
    calls: list[int] = []

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        calls.append(1)
        return "<think>Okay, the user wants" if len(calls) == 1 else ""

    with pytest.raises(ValueError, match="no usable answer"):
        gen.answer(chat, "w", [], PICK, {"q": "Q", "level": "senior"}, _quiet)
    assert len(calls) == 2


# ---------------------------------------- 7: bad reference replies are skipped
def test_bad_reference_sources_never_stop_the_corpus(paths: HubPaths) -> None:
    def get(url: str) -> bytes:
        if "arxiv" in url:
            return b"Rate exceeded."
        return b"[]"  # a Wikipedia body that is a JSON array

    docs = refs.corpus(paths, "LLM agents", "ai", online=True, get=get)
    assert docs == []
    with pytest.raises(ValueError, match="not XML"):
        feeds.safe_xml(b"Rate exceeded.")


def test_truncated_or_corrupt_gzip_is_not_an_eoferror() -> None:
    words = b" ".join(str(i * 7919 % 10007).encode() for i in range(3000))
    body = gzip.compress(b"<rss>" + words + b"</rss>")
    assert feeds.gunzip(body[: len(body) // 2], 10_000).startswith(b"<rss>")
    with pytest.raises(ValueError, match="gzip"):
        feeds.gunzip(b"\x1f\x8b" + b"garbage" * 10, 10_000)
    assert len(feeds.gunzip(gzip.compress(b"a" * 100_000), 1000)) == 1000


def test_incomplete_read_becomes_an_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    class Opener:
        def open(self, *_: Any, **__: Any) -> Any:
            raise http.client.IncompleteRead(b"partial")

    monkeypatch.setattr(feeds, "_OPENER", Opener())
    monkeypatch.setattr(
        feeds, "public_url", lambda url: url
    )  # the checked URL is the one sent
    with pytest.raises(OSError):
        feeds.fetch("https://example.org/feed")


def test_cache_entries_with_other_keys_are_skipped(paths: HubPaths) -> None:
    path = refs.cache_path(paths, "Raft")
    path.parent.mkdir(parents=True, exist_ok=True)
    good = {"title": "T", "url": "https://x", "tier": "reference", "text": "t"}
    path.write_text(
        json.dumps({"fetched": "2026-11-22", "docs": [good, {"title": "old"}]})
    )
    assert [d.title for d in refs.cached(paths, "Raft")] == ["T"]


# ---------------------------------------------------- 8: sources.toml typo
def test_a_typo_in_sources_toml_skips_that_file(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    mine = study_dir(paths) / "sources.toml"
    mine.parent.mkdir(parents=True)
    mine.write_text('[sources.x]\nurl = "https://x\n')
    assert sources.registry(paths)  # the built-in sources still come through
    assert "skipped" in capsys.readouterr().err


# -------------------------------------------------- 9: golden.toml problems
def test_flag_case_with_a_del_character_stays_valid_toml(paths: HubPaths) -> None:
    err = "Adding a node moves about 1/N of the keys, not half"
    flags.add_case(paths, "2026-11-22-a#1", "Q\x7f?", "About\x7f half.", [err])
    cases = evals.load_cases(paths)
    assert any(c.id.startswith("flag-") and "\x7f" in c.answer for c in cases)


def test_broken_golden_toml_keeps_the_built_in_cases(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    mine = study_dir(paths) / "golden.toml"
    mine.parent.mkdir(parents=True)
    mine.write_text("[[case]]\nid = \x7f\n")
    assert evals.load_cases(paths)
    mine.write_text('[[case]]\nid = "x"\nq = "Q"\n')  # no answer
    assert all(c.id != "x" for c in evals.load_cases(paths))
    assert "skipped" in capsys.readouterr().err


# ----------------------------------------------- 10, 11: notes file formats
def _gap(note: Path) -> dict[str, str]:
    return {"file": str(note), "heading": "Raft", "problem": "p", "fix": "f"}


def test_non_utf8_note_is_not_staged(paths: HubPaths, tmp_path: Path) -> None:
    note = tmp_path / "n.md"
    note.write_bytes("# Raft\ncaf\xe9 notes\n".encode("latin-1"))
    assert fixes.stage(paths, [_gap(note)], "2026-11-20", "Raft") == []


def test_applying_a_fix_keeps_crlf_line_endings(
    paths: HubPaths, tmp_path: Path
) -> None:
    note = tmp_path / "n.md"
    note.write_bytes(b"# Raft\r\nline one\r\nline two\r\n")
    pid = fixes.stage(paths, [_gap(note)], "2026-11-20", "Raft")[0]["id"]
    fixes.apply(paths, pid)
    raw = note.read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") and raw.endswith(b"\r\n")
    assert b"line one\r\nline two" in raw


# ------------------------------------------------------- 12: odd kb index
def test_odd_index_files_read_as_empty(paths: HubPaths) -> None:
    d = kb.kb_dir(paths)
    d.mkdir(parents=True)
    (d / "vectors.f32").write_bytes(b"")
    for meta in ("[]", "{}", '{"chunks": [1]}'):
        (d / "index.json").write_text(meta)
        assert kb.load_index(paths)[0]["chunks"] == []


def test_search_with_an_embedder_that_returns_nothing(paths: HubPaths) -> None:
    d = kb.kb_dir(paths)
    d.mkdir(parents=True)
    chunk = {"file": "/n.md", "heading": "H", "text": "t"}
    (d / "index.json").write_text(json.dumps({"files": {}, "chunks": [chunk]}))
    (d / "vectors.f32").write_bytes(array.array("f", [0.0] * kb.DIMS).tobytes())
    assert kb.search(paths, "raft", lambda texts: []) == []


def test_chunks_of_a_missing_notes_folder_are_kept(
    paths: HubPaths, tmp_path: Path
) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    for root in (a, b):
        root.mkdir()
        (root / "n.md").write_text("# H\n" + "Raft leader election text. " * 20)

    def embed(texts: list[str]) -> list[list[float]]:
        return [[1.0] * kb.DIMS for _ in texts]

    kb.build(paths, [a, b], set(), "e", embed, _quiet)
    (b / "n.md").rename(tmp_path / "away.md")  # folder b is unplugged
    b.rmdir()
    kb.build(paths, [a], set(), "e", embed, _quiet)
    files = {c["file"] for c in kb.load_index(paths)[0]["chunks"]}
    assert str(b / "n.md") in files and str(a / "n.md") in files


# ------------------------------------------------------- low severity
def test_detached_head_is_not_reported_as_committed(tmp_path: Path) -> None:
    def run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        code = 1 if argv[:2] == ["git", "symbolic-ref"] else 0
        return subprocess.CompletedProcess(argv, code, "", "")

    status = notes_out.commit(tmp_path, [tmp_path / "n.md"], "m", False, run)
    assert status.startswith("commit skipped: detached HEAD")


def test_long_number_lists_check_in_linear_time() -> None:
    start = time.monotonic()
    sanity.arithmetic("1,2,3,4,5,6,7,8,9," * 2000 + " x")
    sanity.arithmetic("1 x " * 3000 + "= 7")
    assert time.monotonic() - start < 1.0
    assert sanity.arithmetic("1,000 x 3 = 3,500") != []


def test_superscript_note_id_is_ignored() -> None:
    def chat(*_: Any) -> str:
        return json.dumps({"gaps": [{"id": "²", "problem": "p", "fix": "f"}]})

    notes = [{"file": "/n.md", "name": "n.md", "heading": "H", "text": "t"}]
    assert gen.review_notes(chat, "w", PICK, {}, notes) == []


def test_timeout_does_not_switch_structured_output_off() -> None:
    class Rt:
        def chat(self, *_: Any, fmt: Any = None, **__: Any) -> dict[str, str]:
            if fmt is not None:
                raise RuntimeError("/api/chat: timed out")
            return {"text": "{}"}

    chat = _RuntimeChat(Rt())
    with pytest.raises(RuntimeError, match="timed out"):
        chat.json("m", "s", "u", 10, {"type": "object"})
    assert "m" not in chat.no_schema

    class Old(Rt):
        def chat(self, *_: Any, fmt: Any = None, **__: Any) -> dict[str, str]:
            if fmt is not None:
                raise RuntimeError(
                    '/api/chat: HTTP 501 {"error":"structured output is unavailable"}'
                )
            return {"text": "{}"}

    old = _RuntimeChat(Old())
    assert old.json("m", "s", "u", 10, {"type": "object"}) == "{}"
    assert "m" in old.no_schema
