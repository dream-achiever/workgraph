# SPDX-License-Identifier: Apache-2.0
"""Study learning loop: spaced review, coverage, note fixes, quiz, concept map,
budgeted notes index (ADR-0077)."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import (
    coverage,
    curriculum,
    fixes,
    kb,
    linkmap,
    models,
    quiz,
    render,
    runner,
    runner_pick,
    srs,
)

D = dt.date(2026, 11, 20)
EVENING = dt.datetime(2026, 11, 20, 20, 0)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    return HubPaths(tmp_path / "hub")


def embed(texts: list[str]) -> list[list[float]]:
    """Bag-of-words vectors in the first 90 dims (coverage cuts to 96)."""
    out = []
    for t in texts:
        v = [0.0] * 256
        for w in t.lower().split():
            v[sum(map(ord, w)) % 90] += 1.0
        out.append(v)
    return out


def quiet(_: str) -> None:
    pass


# ---------------------------------------------------------------- notes index
def test_kb_budget_defers_whole_files_and_keeps_old_chunks(
    paths: HubPaths, tmp_path: Path
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    for name in ("a", "b", "c"):
        (notes / f"{name}.md").write_text(f"# {name}\n" + f"{name} words here " * 20)
    first = kb.build(paths, [notes], set(), "e", embed, quiet, max_new=1)
    assert first["embedded"] == 1 and first["deferred"] == 2
    assert len(kb.changed_files(paths, [notes], set())) == 2
    rest = kb.build(paths, [notes], set(), "e", embed, quiet)
    assert rest["reused"] == 1 and rest["embedded"] == 2 and rest["chunks"] == 3
    assert kb.changed_files(paths, [notes], set()) == []
    (notes / "b.md").write_text("# b\nchanged text " * 20)
    (notes / "c.md").unlink()
    changed = {p.name for p in kb.changed_files(paths, [notes], set())}
    assert changed == {"b.md", "c.md"}
    again = kb.build(paths, [notes], set(), "e", embed, quiet)
    assert again["files"] == 2 and again["chunks"] == 2


def test_kb_checkpoint_survives_a_crash(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    for i in range(6):
        (notes / f"n{i}.md").write_text(f"# n{i}\n" + f"word{i} text " * 20)
    monkeypatch.setattr(kb, "BATCH", 1)
    monkeypatch.setattr(kb, "CHECKPOINT_CHUNKS", 2)
    calls = {"n": 0}

    def flaky(texts: list[str]) -> list[list[float]]:
        calls["n"] += 1
        if calls["n"] == 5:
            raise RuntimeError("ollama died")
        return embed(texts)

    with pytest.raises(RuntimeError):
        kb.build(paths, [notes], set(), "e", flaky, quiet)
    meta, _ = kb.load_index(paths)
    assert len(meta["files"]) == 4  # two checkpoints of two files each
    again = kb.build(paths, [notes], set(), "e", embed, quiet)
    assert again["reused"] == 4 and again["embedded"] == 2


def test_kb_one_writer_at_a_time(paths: HubPaths, tmp_path: Path) -> None:
    import fcntl
    import os

    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "a.md").write_text("# a\n" + "alpha words " * 20)
    d = kb.kb_dir(paths)
    d.mkdir(parents=True)
    fd = os.open(d / ".build.lock", os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)  # another process is building
    try:
        with pytest.raises(kb.IndexBusy):
            kb.build(paths, [notes], set(), "e", embed, quiet)
    finally:
        os.close(fd)
    assert kb.build(paths, [notes], set(), "e", embed, quiet)["embedded"] == 1


def test_kb_reader_survives_a_half_swapped_save(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "a.md").write_text("# a\n" + "alpha words " * 20)
    kb.build(paths, [notes], set(), "e", embed, quiet)
    (notes / "b.md").write_text("# b\n" + "beta words " * 20)
    kb.build(paths, [notes], set(), "e", embed, quiet)
    d = kb.kb_dir(paths)
    # crash between the swaps: new vectors in place, new metadata still in .tmp
    meta = json.loads((d / "index.json").read_text())
    (d / "index.json.tmp").write_text(json.dumps(meta))
    meta["chunks"] = meta["chunks"][:1]
    (d / "index.json").write_text(json.dumps(meta))
    monkeypatch.setattr(kb.time, "sleep", lambda _s: None)
    got, vecs = kb.load_index(paths)
    assert len(got["chunks"]) == 2 and len(vecs) == 2 * kb.dims_of(got)
    (d / "index.json.tmp").unlink()
    assert kb.load_index(paths)[0]["chunks"] == []  # truly broken: start over


# ---------------------------------------------------------------- spaced review
def _pack(packs: Path, name: str, n: int = 3) -> None:
    d = packs / name
    d.mkdir(parents=True)
    qs = [
        {"q": f"Q{i}", "level": "basic", "answer_md": f"A{i}", "tldr": f"T{i}"}
        for i in range(1, n + 1)
    ]
    (d / "pack.json").write_text(json.dumps({"title": name, "questions": qs}))


def test_srs_boxes_and_due_order(paths: HubPaths) -> None:
    data = srs.load(paths)
    srs.add_pack(data, "2026-11-18-a", 2, dt.date(2026, 11, 18))
    srs.add_pack(data, "2026-11-19-b", 2, dt.date(2026, 11, 19))
    assert srs.due(data, dt.date(2026, 11, 19), 5) == [
        "2026-11-18-a#1",
        "2026-11-18-a#2",
    ]
    assert srs.due(data, D, 9, exclude="2026-11-18-a") == [
        "2026-11-19-b#1",
        "2026-11-19-b#2",
    ]
    srs.seen(data, "2026-11-18-a#1", D)
    item = data["items"]["2026-11-18-a#1"]
    # shown is exposure, not recall: same box, back after the box-0 interval
    assert item["box"] == 0 and item["due"] == "2026-11-21"
    assert srs.graded(data, "2026-11-18-a#1", 9, D) == 1
    assert srs.graded(data, "2026-11-18-a#1", 9, D) == 2
    assert srs.graded(data, "2026-11-18-a#1", 5, D) == 2  # weak: stays
    assert srs.graded(data, "2026-11-18-a#1", 2, D) == 0  # poor: back to start
    srs.save(paths, data)
    assert srs.load(paths)["items"]["2026-11-18-a#1"]["score"] == 2


def test_generate_adds_review_cards_and_map(paths: HubPaths, tmp_path: Path) -> None:
    from test_agents_study import FakeChat

    cfg = cfgmod.StudyConfig(roles=["backend-senior"], questions=3, review_cards=2)
    roles = models.Roles("big", "small", "")
    first = runner.generate(
        paths, cfg, roles, FakeChat(), None, EVENING - dt.timedelta(days=1), quiet
    )
    assert json.loads((first.pack_dir / "pack.json").read_text())["reviews"] == []
    logs: list[str] = []
    second = runner.generate(paths, cfg, roles, FakeChat(), None, EVENING, logs.append)
    pack = json.loads((second.pack_dir / "pack.json").read_text())
    assert [r["key"] for r in pack["reviews"]] == [
        f"{first.pack_dir.name}#1",
        f"{first.pack_dir.name}#2",
    ]
    assert any("2 review card(s)" in line for line in logs)
    cards = render.cards(pack, "2026-11-20")
    assert len(cards) == 1 + 1 + 3 + 2 and "Spaced review" in cards[-1]
    items = srs.load(paths)["items"]
    assert items[f"{first.pack_dir.name}#1"]["box"] == 0  # shown, not attempted
    assert items[f"{first.pack_dir.name}#1"]["seen"] == 1
    assert items[f"{second.pack_dir.name}#3"]["box"] == 0


# ---------------------------------------------------------------- coverage
def test_coverage_levels_cache_and_weak_first(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "raft.md").write_text("# Raft\n" + "raft consensus leader election\n" * 4)
    kb.build(paths, [notes], set(), "e", embed, quiet)
    roles = {"r": curriculum.Role("r", "R", "", ("raft consensus", "bloom filter"))}
    monkeypatch.setattr(coverage, "STRONG", 0.5)
    monkeypatch.setattr(coverage, "THIN", 0.3)
    rows = coverage.compute(paths, roles, ["r"], embed)
    by = {r.concept: r for r in rows}
    assert by["raft consensus"].level == "strong"
    assert by["raft consensus"].file.endswith("raft.md")
    assert by["bloom filter"].level == "missing"
    calls: list[int] = []

    def counting(texts: list[str]) -> list[list[float]]:
        calls.append(1)
        return embed(texts)

    coverage.compute(paths, roles, ["r"], counting)
    assert calls == []  # cached
    scores = coverage.cached_scores(paths)
    pick = curriculum.next_concept(
        roles, ["r"], [], rank=lambda c: scores.get(c.lower(), 1.0)
    )
    assert (pick.concept, pick.source) == ("bloom filter", "weak-notes")
    md = coverage.markdown(rows, notes / "daily-study", "2026-11-20")
    assert "| bloom filter | missing |" in md and "(../raft.md)" in md


# ---------------------------------------------------------------- note fixes
NOTE = "# Top\nintro\n\n## Raft\nRaft has two roles.\n\n## Paxos\npaxos text\n"


def test_fixes_stage_diff_apply_and_refuse_changed(
    paths: HubPaths, tmp_path: Path
) -> None:
    note = tmp_path / "n.md"
    note.write_text(NOTE)
    gap = {
        "file": str(note),
        "heading": "Top > Raft",
        "problem": "missing candidate",
        "fix": "Raft has three roles: leader, follower, candidate.",
    }
    html_gap = {**gap, "file": str(tmp_path / "x.html")}
    staged = fixes.stage(paths, [gap, html_gap], "2026-11-20", "Raft")
    assert len(staged) == 1
    assert fixes.stage(paths, [gap], "2026-11-20", "Raft") == []  # no duplicate
    pid = staged[0]["id"]
    d = fixes.diff(fixes.get(paths, pid))
    assert "+> Raft has three roles" in d
    fixes.apply(paths, pid)
    text = note.read_text()
    assert text.index("three roles") < text.index("## Paxos")
    assert text.startswith("# Top\nintro\n\n## Raft\nRaft has two roles.")
    assert fixes.list_fixes(paths) == []
    with pytest.raises(ValueError):
        fixes.apply(paths, pid)
    gap2 = {**gap, "heading": "Top > Paxos", "fix": "Multi-Paxos."}
    pid2 = fixes.stage(paths, [gap2], "2026-11-20", "Paxos")[0]["id"]
    note.write_text(note.read_text().replace("paxos text", "edited by me"))
    with pytest.raises(ValueError, match="changed since"):
        fixes.apply(paths, pid2)
    fixes.reject(paths, pid2)
    assert fixes.get(paths, pid2)["status"] == "rejected"


# ---------------------------------------------------------------- quiz
class GradeChat:
    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        score = 9 if "leader" in user.split("Candidate's answer:")[1] else 2
        return json.dumps(
            {"score": score, "good": ["g"], "missed": ["m"], "feedback": "f"}
        )


def test_quiz_grades_moves_boxes_and_logs(paths: HubPaths) -> None:
    packs = runner.packs_dir(paths)
    _pack(packs, "2026-11-19-raft", 2)
    data = srs.load(paths)
    srs.add_pack(data, "2026-11-19-raft", 2, dt.date(2026, 11, 19))
    srs.save(paths, data)
    items = quiz.pick(paths, "", D, 5)
    assert [i["key"] for i in items] == ["2026-11-19-raft#1", "2026-11-19-raft#2"]
    answers = iter(["the leader replicates", "no idea"])
    said: list[str] = []
    res = quiz.run(
        paths, GradeChat(), "m", items, lambda p: next(answers), said.append, D
    )
    assert [r["score"] for r in res] == [9, 2]
    boxes = {k: v["box"] for k, v in srs.load(paths)["items"].items()}
    assert boxes == {"2026-11-19-raft#1": 1, "2026-11-19-raft#2": 0}
    assert any("Score 9/10" in s for s in said)
    log = (cfgmod.study_dir(paths) / "quiz-log.jsonl").read_text().splitlines()
    assert len(log) == 2
    assert quiz.grade(GradeChat(), "m", "q", "ref", "  ")["score"] == 0


# ---------------------------------------------------------------- concept map
def test_see_also_and_map(tmp_path: Path) -> None:
    packs = tmp_path / "packs"
    for name, files in (
        ("2026-11-18-a", ["/n/x.md"]),
        ("2026-11-19-b", ["/n/x.md", "/n/y.md"]),
        ("2026-11-20-c", ["/n/x.md", "/n/y.md"]),
    ):
        (packs / name).mkdir(parents=True)
        (packs / name / "pack.json").write_text(
            json.dumps(
                {
                    "title": name[11:].upper(),
                    "notes": [{"file": f, "heading": ""} for f in files],
                }
            )
        )
    loaded = linkmap.load_packs(packs)
    also = linkmap.see_also(loaded, "2026-11-20-c")
    assert [(s["name"], s["shared"]) for s in also] == [
        ("2026-11-19-b", 2),
        ("2026-11-18-a", 1),
    ]
    md = linkmap.map_markdown(loaded, Path("/n/daily-study"))
    assert "```mermaid" in md and "c_2026_11_20_c --> f__n_x_md" in md
    assert "[x.md](../x.md) — 3 concept(s)" in md


def test_write_back_commits_side_files(paths: HubPaths, tmp_path: Path) -> None:
    from workgraph.agents.study import notes_out

    repo = tmp_path / "kb"
    repo.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    cfg = cfgmod.StudyConfig(notes_paths=[str(repo)])
    pack: dict[str, Any] = {
        "title": "C",
        "questions": [],
        "see_also": [
            {"day": "2026-11-19", "title": "B", "name": "2026-11-19-b", "shared": 1}
        ],
    }
    res = runner.write_back(
        cfg,
        pack,
        "2026-11-20",
        "c",
        quiet,
        {"MAP.md": "# map\n", "COVERAGE.md": "# cov\n"},
    )
    assert res["status"] == "committed"
    tracked = subprocess.run(
        ["git", "-C", str(repo), "ls-files"], capture_output=True, text=True
    ).stdout.split()
    assert sorted(tracked) == [
        "README.md",  # the repo's front page links today's note (ADR-0077 §32)
        "daily-study/2026-11-20-c.md",
        "daily-study/COVERAGE.md",
        "daily-study/MAP.md",
        "daily-study/README.md",
    ]
    note = (repo / "daily-study" / "2026-11-20-c.md").read_text()
    assert "[B](2026-11-19-b.md)" in note
    assert notes_out.INDEX_HEAD in (repo / "daily-study" / "README.md").read_text()
    front = (repo / "README.md").read_text()
    assert front.startswith(notes_out.FRONT_START)
    assert "[Today: C](daily-study/2026-11-20-c.md)" in front


def test_pack_never_written_is_written_once(tmp_path: Path) -> None:
    repo = tmp_path / "kb"
    repo.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    pack_dir = tmp_path / "packs" / "2026-11-19-consistent-hashing"
    pack_dir.mkdir(parents=True)
    pack = {"title": "Consistent hashing", "questions": []}
    (pack_dir / "pack.json").write_text(json.dumps(pack))
    # no notes folder configured: nothing to do
    assert not runner.ensure_written(cfgmod.StudyConfig(), pack_dir, quiet)
    cfg = cfgmod.StudyConfig(notes_paths=[str(repo)])
    assert runner.ensure_written(cfg, pack_dir, quiet)
    saved = json.loads((pack_dir / "pack.json").read_text())
    assert saved["notes_write"]["status"] == "committed"
    assert (repo / "daily-study" / "2026-11-19-consistent-hashing.md").is_file()
    commits = subprocess.run(
        ["git", "-C", str(repo), "rev-list", "--count", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    # second tick: already written, no new commit
    assert not runner.ensure_written(cfg, pack_dir, quiet)
    again = subprocess.run(
        ["git", "-C", str(repo), "rev-list", "--count", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert commits == again == "1"
    # a failed write is retried
    saved["notes_write"] = {"error": "disk full"}
    (pack_dir / "pack.json").write_text(json.dumps(saved))
    assert runner.ensure_written(cfg, pack_dir, quiet)


def test_refresh_notes_only_when_changed(paths: HubPaths, tmp_path: Path) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "a.md").write_text("# a\nalpha beta gamma " * 10)
    cfg = cfgmod.StudyConfig(notes_paths=[str(notes)])
    first = runner.refresh_notes(paths, cfg, "e", embed, quiet)
    assert first is not None and first["embedded"] == 1
    assert runner.refresh_notes(paths, cfg, "e", embed, quiet) is None


def test_config_new_fields_roundtrip(paths: HubPaths) -> None:
    cfgmod.save(paths, cfgmod.StudyConfig(review_cards=4, prefer_weak=False))
    again = cfgmod.load(paths)
    assert again.review_cards == 4 and not again.prefer_weak
    with pytest.raises(ValueError):
        cfgmod.StudyConfig(review_cards=9).validate()


# ---------------------------------------------------------------- improve
def _improve_pack(packs: Path, name: str, check: dict[str, Any] | None) -> Path:
    d = packs / name
    d.mkdir(parents=True)
    q: dict[str, Any] = {"q": "Q1", "level": "basic", "answer_md": "Old answer."}
    if check is not None:
        q["check"] = check
    (d / "pack.json").write_text(
        json.dumps({"title": name, "role": "r", "role_title": "R", "questions": [q]})
    )
    return d


class JudgeChat:
    """Reviewer flags one claim; judge agrees; the fix is accepted."""

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        if "check an interview answer" in user:
            ok = "Better answer" in user
            return json.dumps(
                {"ok": ok, "issues": [] if ok else ["error"], "tldr": "One line."}
            )
        if "Another reviewer says" in user:  # the better answer fixed the error
            answer = user.split("<<<", 1)[1].split(">>>", 1)[0]
            valid = "Better answer" not in answer
            return json.dumps({"verdicts": [{"n": 1, "valid": valid}]})
        return "Better answer, long enough to keep. " * 10


def test_improve_rechecks_old_and_disputed_once_per_reviewer(
    paths: HubPaths, tmp_path: Path
) -> None:
    from workgraph.agents.study import improve

    packs = tmp_path / "packs"
    _improve_pack(packs, "2026-11-18-a", None)  # before cross-checking
    current = {"status": "verified", "reviewer": "rev", "version": 2}
    _improve_pack(packs, "2026-11-19-b", current)
    got = improve.candidates(packs, "rev")
    assert [d.name for d, _ in got] == ["2026-11-18-a"]
    _improve_pack(packs, "2026-11-17-c", {"status": "verified", "reviewer": "rev"})
    # an answer checked by the older pipeline is re-checked once with the new one
    assert [d.name for d, _ in improve.candidates(packs, "rev")] == [
        "2026-11-18-a",
        "2026-11-17-c",
    ]
    (packs / "2026-11-17-c" / "pack.json").unlink()
    assert len(improve.candidates(packs, "newer-model")) == 2  # a better reviewer

    res = improve.improve_one(
        paths, packs, JudgeChat(), "writer", "rev", lambda r: "focus", quiet
    )
    assert res is not None and res[2] is True
    q = json.loads((packs / "2026-11-18-a" / "pack.json").read_text())["questions"][0]
    assert q["answer_md"].startswith("Better answer") and q["revised"]
    assert q["check"]["status"] == "fixed" and q["check"]["tried"] == ["rev"]
    assert improve.candidates(packs, "rev") == []  # never twice with one reviewer
    st = improve.stats(paths)["rev"]
    assert st == {"answers": 1, "confirmed": 1, "rejected": 0, "open": 0}


def test_improve_skips_when_another_run_holds_the_lock(
    paths: HubPaths, tmp_path: Path
) -> None:
    import fcntl
    import os

    from workgraph.agents.study import improve

    packs = tmp_path / "packs"
    _improve_pack(packs, "2026-11-18-a", None)
    d = cfgmod.study_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / ".improve.lock", os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert (
            improve.improve_one(
                paths, packs, JudgeChat(), "w", "rev", lambda r: "", quiet
            )
            is None
        )
    finally:
        os.close(fd)


def test_raw_answer_keeps_the_diagram_for_the_reviewer() -> None:
    from workgraph.agents.study import generate as gen
    from workgraph.agents.study import improve

    q = {"answer_md": "Text.", "diagram": {"kind": "table", "columns": ["a"]}}
    body, spec = gen.split_answer(improve.raw_answer(q))
    assert body == "Text." and spec == q["diagram"]


def test_related_notes_search_while_another_build_runs(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "ring.md").write_text("# Ring\n" + "consistent hashing ring nodes " * 20)
    kb.build(paths, [notes], set(), "e", embed, quiet)
    cfg = cfgmod.StudyConfig(notes_paths=[str(notes)])

    def busy(*_a: Any, **_k: Any) -> dict[str, int]:
        raise kb.IndexBusy("busy")

    monkeypatch.setattr(kb, "build", busy)
    monkeypatch.setattr(runner_pick, "NOTE_MIN_SCORE", 0.0)
    roles = models.Roles("w", "r", "e")
    got = runner.related_notes(paths, cfg, roles, embed, "consistent hashing", quiet)
    assert got and got[0]["name"] == "ring.md"


def test_hybrid_keywords_rank_the_named_section_first() -> None:
    assert kb.terms("Design a Parking Lot system") == ["parking", "lot"]
    words = kb.terms("consistent hashing")
    assert kb.lexical(words, "6. Consistent Hashing", "") == 1.0
    assert kb.lexical(words, "Caching", "uses consistent hashing here") == 0.5
    assert kb.lexical(words, "Semantic cache", "embeddings") == 0.0
    assert kb.lexical([], "x", "y") == 0.0
