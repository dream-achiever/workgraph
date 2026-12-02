# SPDX-License-Identifier: Apache-2.0
"""The daily pack is correct: the check settles, primers are repaired, the core
is cut only from checked text, and every pack's PDF lands in the notes repo."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import policy
from workgraph.agents.study import check, improve, notes_out, runner, understand
from workgraph.agents.study import config as cfgmod

DISPUTED = {"version": 2, "status": "disputed", "open": ["wrong"], "tries": 2,
            "reviewers": ["r"]}  # fmt: skip
VERIFIED = {"version": 2, "status": "verified", "reviewers": ["r"], "tries": 1}
PRIMER_MD = "## The problem\nKeys move.\n\n## The idea\nHash both onto a ring."


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(True, False, "?"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _primer(c: dict[str, Any]) -> dict[str, Any]:
    return {"q": "The basics behind C", "answer_md": PRIMER_MD, "check": dict(c)}


def _pack(paths: HubPaths, name: str, pack: dict[str, Any]) -> Path:
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True)
    (d / "pack.json").write_text(json.dumps(pack))
    return d


# ------------------------------------------------------------- the check
def test_omissions_and_judgement_calls_are_not_errors() -> None:
    # they made answers "disputed" for ever: missing points have their own list
    assert "leaves out something an interviewer expects" not in check.VERIFY
    text = " ".join(check.VERIFY.split())
    assert "missing points are checked separately" in text
    assert "already corrected is invalid" in text


class Judge:
    """Reviewer always finds "wrong claim"; the judge confirms it only while
    the answer under review still says "WRONG"."""

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        if "check an interview answer" in user:
            bad = "WRONG" in user
            return json.dumps({"ok": not bad, "issues": ["wrong claim"] if bad else [],
                               "must_cover": [], "tldr": "Short."})  # fmt: skip
        if "Another reviewer says" in user:
            answer = user.split("<<<", 1)[1].split(">>>", 1)[0]
            n = len([x for x in user.splitlines() if x[:2].rstrip(".").isdigit()])
            return json.dumps({"verdicts": [
                {"n": i, "valid": "WRONG" in answer, "why": "."}
                for i in range(1, n + 1)]})  # fmt: skip
        if "Fix every" in user or "Errors (fix each)" in user:
            return "A corrected answer that is long enough to keep. " * 8
        return json.dumps({"claims": []})


def test_a_revision_is_judged_on_the_errors_it_was_asked_to_fix() -> None:
    res = check.check_answer(
        Judge(), "w", check.Panel(["r"], "j"), "sys", "Q?", "WRONG " * 60,
        lambda m: None,
    )  # fmt: skip
    assert res["revised"] and res["check"]["status"] == "fixed"
    assert res["check"]["version"] == check.CHECK_VERSION


# ------------------------------------------------------------- the repair
def test_failed_answers_get_one_more_try_under_the_new_check() -> None:
    # tries used up under v2: retried once now that omissions are not errors
    assert improve.priority({"check": dict(DISPUTED)}, ["r"]) == 1
    incomplete = {**VERIFIED, "status": "incomplete", "tries": 2}
    assert improve.priority({"check": incomplete}, ["r"]) == 4
    # a verified v2 answer is not checked again
    assert improve.priority({"check": dict(VERIFIED)}, ["r"]) is None
    v3 = {**DISPUTED, "version": check.CHECK_VERSION}
    assert improve.priority({"check": v3}, ["r"]) is None  # waits for a new model


def test_a_failed_primer_is_repaired_like_an_answer(paths: HubPaths) -> None:
    packs = runner.packs_dir(paths)
    q = {"q": "q", "answer_md": "a", "check": VERIFIED}
    pack = {"concept": "c", "primer": _primer(DISPUTED), "questions": [q]}
    d = _pack(paths, "2026-12-01-c", pack)
    assert improve.any_failed(packs)
    assert improve.candidates(packs, ["r"], only_failed=True) == [(d, improve.PRIMER)]
    assert improve.label(improve.PRIMER) == "primer" and improve.label(0) == "Q1"


def test_primer_repair_drops_a_core_cut_from_it(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = {"concept": "c", "primer": _primer(DISPUTED), "questions": [],
            "understand": {"big_idea": "x", "keep": ["a"]}}  # fmt: skip
    d = _pack(paths, "2026-12-01-c", pack)

    def recheck(p: dict[str, Any], i: int, *a: Any, **k: Any) -> bool:
        assert i == improve.PRIMER
        p["primer"]["check"] = {**VERIFIED, "version": check.CHECK_VERSION}
        p["primer"]["answer_md"] = PRIMER_MD + "\nFixed."
        return True

    monkeypatch.setattr(improve, "recheck", recheck)
    got = improve.improve_one(paths, runner.packs_dir(paths), lambda *a: "", "w",
                              ["r"], lambda r: "", lambda m: None)  # fmt: skip
    assert got == (d, improve.PRIMER, True)
    saved = json.loads((d / "pack.json").read_text())
    assert "understand" not in saved  # written again from the fixed primer


# ------------------------------------------------------------- the core
def test_the_core_is_never_cut_from_a_failed_primer() -> None:
    bad_q = {"q": "Q1", "tldr": "wrong tl;dr", "check": {"status": "disputed",
             "open": ["x"]}}  # fmt: skip
    good_q = {"q": "Q2", "tldr": "right", "check": VERIFIED}
    pack = {"one_liner": "One.", "primer": _primer(DISPUTED),
            "questions": [bad_q, good_q]}  # fmt: skip
    assert understand.checked_primer(pack) == ""
    src = understand.source_of(pack)
    assert "Hash both onto a ring" not in src and "wrong tl;dr" not in src
    assert "right" in src
    assert understand.fallback(pack)["fix"] == ""
    pack["primer"]["check"] = dict(VERIFIED)
    assert "Hash both onto a ring" in understand.source_of(pack)


def test_a_core_is_stale_when_its_primer_changed_or_failed() -> None:
    pack: dict[str, Any] = {"primer": _primer(VERIFIED)}
    assert not understand.stale(pack)  # no core
    pack["understand"] = {"big_idea": "x"}  # written before fingerprints
    assert not understand.stale(pack)
    pack["primer"]["check"] = dict(DISPUTED)
    assert understand.stale(pack)
    assert runner._needs_core(pack)
    pack["primer"]["check"] = dict(VERIFIED)
    pack["understand"]["primer_sha"] = understand.primer_sha(pack)
    assert not understand.stale(pack) and not runner._needs_core(pack)
    pack["primer"]["answer_md"] += "\nchanged"
    assert understand.stale(pack)
    assert runner._needs_core({"primer": {}})  # no core yet


# ------------------------------------------------------------- PDFs
def _printed(d: Path, html: str = "<p>v1</p>") -> None:
    (d / "reader.html").write_text(html)
    (d / "study.pdf").write_bytes(b"%PDF-1.7 " + html.encode())


def test_pdfs_are_copied_once_and_again_only_when_the_pack_changed(
    tmp_path: Path,
) -> None:
    d = tmp_path / "packs" / "2026-12-01-c"
    d.mkdir(parents=True)
    out = tmp_path / "notes" / "daily-study"
    assert notes_out.sync_pdfs([d], out) == []  # not printed yet
    _printed(d)
    assert notes_out.sync_pdfs([d], out) == [out / "2026-12-01-c.pdf"]
    assert (out / "2026-12-01-c.pdf").read_bytes().startswith(b"%PDF")
    (d / "study.pdf").write_bytes(b"%PDF-1.7 printed again, new date")
    assert notes_out.sync_pdfs([d], out) == []  # same page: no new version
    _printed(d, "<p>v2</p>")
    assert notes_out.sync_pdfs([d], out) == [out / "2026-12-01-c.pdf"]
    (out / "2026-12-01-c.pdf").unlink()
    assert notes_out.sync_pdfs([d], out) == [out / "2026-12-01-c.pdf"]  # restored


def test_publish_pdfs_commits_and_pushes_like_the_notes(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    for name in ("2026-11-30-a", "2026-12-01-b"):
        _printed(_pack(paths, name, {"concept": name}))
    calls: list[tuple[Path, list[Path], str, bool]] = []
    monkeypatch.setattr(
        notes_out, "commit", lambda *a: calls.append(a) or "committed, pushed"
    )
    cfg = cfgmod.StudyConfig(notes_paths=[str(notes)], notes_push=True)
    assert runner.publish_pdfs(paths, cfg, lambda m: None) == {}  # off by default
    cfg.notes_pdf = True
    got = runner.publish_pdfs(paths, cfg, lambda m: None)
    assert got["status"] == "committed, pushed" and len(got["copied"]) == 2
    folder, files, msg, push = calls[0]
    assert folder == notes and push and msg == "docs(study): study PDF 2 packs"
    assert [f.name for f in files] == ["2026-11-30-a.pdf", "2026-12-01-b.pdf"]
    assert runner.publish_pdfs(paths, cfg, lambda m: None)["status"] == "up to date"
    assert len(calls) == 1  # nothing new: no empty commit


def test_notes_pdf_setting_round_trips(paths: HubPaths) -> None:
    cfg = cfgmod.StudyConfig(notes_pdf=True)
    assert cfg.to_json()["notes"]["pdf"] is True
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).notes_pdf is True
    assert cfgmod.StudyConfig().notes_pdf is False  # off unless asked: no surprise


def test_the_notes_index_links_each_pdf(tmp_path: Path) -> None:
    pack = {"title": "Ring", "questions": []}
    notes_out.write(pack, "2026-12-01", "c", tmp_path, "daily-study")
    (tmp_path / "daily-study" / "2026-12-01-c.pdf").write_bytes(b"%PDF")
    notes_out.write(pack, "2026-12-01", "c", tmp_path, "daily-study")
    index = (tmp_path / "daily-study" / "README.md").read_text()
    assert "[Ring](2026-12-01-c.md) · [PDF](2026-12-01-c.pdf)" in index
