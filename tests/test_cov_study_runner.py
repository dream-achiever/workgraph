# SPDX-License-Identifier: Apache-2.0
"""Study runner edge cases: state, rendering with a (fake) browser, notes,
reviews, improve and tick (ADR-0077). No real browser, model or wallpaper."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import (
    coverage,
    fixes,
    improve,
    kb,
    models,
    notes_out,
    runner,
    screenshot,
    srs,
)

EVENING = dt.datetime(2026, 11, 19, 20, 0)
ROLES = models.Roles("w", "r", "e")


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _pack(paths: HubPaths, name: str, n: int = 2, **extra: Any) -> Path:
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True)
    qs = [{"q": f"Q{i}", "level": "basic", "answer_md": f"A{i}"} for i in range(n)]
    pack = {"concept": "Raft", "title": "Raft", "questions": qs, **extra}
    (d / "pack.json").write_text(json.dumps(pack))
    return d


def _logs() -> tuple[list[str], Any]:
    out: list[str] = []
    return out, out.append


# ------------------------------------------------------------------ state
def test_corrupt_state_falls_back_to_defaults(paths: HubPaths) -> None:
    runner.state_path(paths).parent.mkdir(parents=True)
    runner.state_path(paths).write_text("{broken")
    assert runner.load_state(paths) == {
        "history": [], "rotation": {}, "showing": False, "paused": False,
    }  # fmt: skip


def test_slug_falls_back_for_symbols() -> None:
    assert runner.slug("!!!") == "concept"
    assert runner.slug("Raft & Paxos: consensus") == "raft-paxos-consensus"


# ------------------------------------------------------------------ render
def test_render_pack_shoots_every_card_with_a_browser(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = _pack(paths, "2026-11-19-raft")
    browser = tmp_path / "Chrome"
    shots: list[tuple[Any, ...]] = []
    monkeypatch.setattr(screenshot, "find_browser", lambda: browser)
    monkeypatch.setattr(screenshot, "screen", lambda: screenshot.Screen(800, 600, 2))

    def fake_shoot(b: Path, html: Path, png: Path, scr: Any, profile: Path) -> None:
        shots.append((b, html.name, png.name, profile))
        png.write_bytes(b"png")

    monkeypatch.setattr(screenshot, "shoot", fake_shoot)
    monkeypatch.setattr(
        screenshot, "print_pdf", lambda b, h, pdf, prof: pdf.write_bytes(b"%PDF")
    )
    logs, log = _logs()
    pngs = runner.render_pack(d, paths, log)
    assert (d / "index.html").is_file()
    assert pngs == runner.card_pngs(d) and len(pngs) == len(shots) >= 2
    assert shots[0][:3] == (browser, "card-01.html", "card-01.png")
    assert shots[0][3] == cfgmod.study_dir(paths) / ".browser-profile"
    assert (d / "cards" / "card-01.html").read_text()
    assert logs[0] == f"rendered {len(pngs)} cards at 800x600@2x"
    assert logs[1].endswith("(copied to no sync folder)")
    assert runner.open_target(d) == [d / "study.pdf"]
    assert (d / "reader.html").is_file()


# ------------------------------------------------------------------ generate
def test_generate_existing_pack_without_cards_is_rendered(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = _pack(paths, "2026-11-19-raft")
    rendered: list[Path] = []

    def fake_render(p: Path, h: HubPaths, log: Any) -> list[Path]:
        rendered.append(p)
        return []

    monkeypatch.setattr(runner, "render_pack", fake_render)
    res = runner.generate(
        paths, cfgmod.StudyConfig(), ROLES, lambda *a: "", None, EVENING, print
    )
    assert (res.pack_dir, res.created, res.concept) == (d, False, "Raft")
    assert rendered == [d]


def test_generate_logs_staged_note_fixes(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import generate as gen

    def fake_build(chat, writer, reviewer, pick, n, log, notes, **kw):  # type: ignore[no-untyped-def]
        return {"title": "Raft", "questions": [], "notes_review": [{"x": 1}]}

    monkeypatch.setattr(gen, "build_pack", fake_build)
    monkeypatch.setattr(
        fixes, "stage", lambda paths, gaps, day, title: [{"id": "abcd1234"}]
    )
    monkeypatch.setattr(runner, "render_pack", lambda *a: [])
    logs, log = _logs()
    cfg = cfgmod.StudyConfig(roles=["backend-senior"], prefer_weak=False)
    res = runner.generate(paths, cfg, ROLES, lambda *a: "", None, EVENING, log,
                          concept="Raft")  # fmt: skip
    assert res.created and res.concept == "Raft"
    pack = json.loads((res.pack_dir / "pack.json").read_text())
    assert pack["fixes_staged"] == ["abcd1234"]
    assert any("1 fix(es) for your notes staged" in m for m in logs)


# ------------------------------------------------------------------ notes
def test_related_notes_logs_index_and_filters_by_score(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = cfgmod.StudyConfig(notes_paths=[str(tmp_path)])
    monkeypatch.setattr(
        kb, "build", lambda *a: {"files": 3, "chunks": 9, "embedded": 2}
    )
    hits = [kb.Hit("/n/a.md", "H", "t", 0.9), kb.Hit("/n/b.md", "H", "t", 0.1)]
    monkeypatch.setattr(kb, "search", lambda paths, c, embed, k: hits)
    logs, log = _logs()
    out = runner.related_notes(paths, cfg, ROLES, lambda t: [], "Raft", log)
    assert out == [{"file": "/n/a.md", "name": "a.md", "heading": "H", "text": "t",
                    "score": 0.9}]  # fmt: skip
    assert logs == ["notes index: 3 files, 9 chunks (2 newly embedded)"]
    assert runner.related_notes(paths, cfg, ROLES, None, "Raft", log) == []


def test_related_notes_errors_are_skipped(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = cfgmod.StudyConfig(notes_paths=[str(tmp_path)])

    def broken(*a: Any) -> Any:
        raise RuntimeError("embedder crashed")

    monkeypatch.setattr(kb, "build", broken)
    logs, log = _logs()
    assert runner.related_notes(paths, cfg, ROLES, lambda t: [], "Raft", log) == []
    assert logs == ["notes skipped: embedder crashed"]


def test_write_back_reports_write_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = cfgmod.StudyConfig(notes_paths=[str(tmp_path)])

    def denied(*a: Any) -> Any:
        raise PermissionError("read-only folder")

    monkeypatch.setattr(notes_out, "write", denied)
    logs, log = _logs()
    assert runner.write_back(cfg, {"title": "T"}, "2026-11-19", "t", log) == {
        "error": "read-only folder"
    }
    assert logs == ["could not write the note: read-only folder"]
    assert runner.write_back(cfgmod.StudyConfig(), {}, "d", "n", log) == {}


def test_write_back_without_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = cfgmod.StudyConfig(notes_paths=[str(tmp_path)], notes_commit=False)
    monkeypatch.setattr(notes_out, "commit", lambda *a: pytest.fail("committed"))
    pack = {"title": "Raft", "questions": [{"q": "Q", "level": "basic",
                                            "answer_md": "A"}]}  # fmt: skip
    _, log = _logs()
    res = runner.write_back(cfg, pack, "2026-11-19", "raft", log)
    assert res["status"] == "written"
    assert Path(res["file"]) == tmp_path / "daily-study" / "2026-11-19-raft.md"
    assert Path(res["file"]).is_file()


def test_schedule_reviews_drops_items_whose_pack_is_gone(paths: HubPaths) -> None:
    _pack(paths, "2026-11-10-old", 1)
    data = srs.load(paths)
    data["items"]["2026-11-01-gone#1"] = {"box": 0, "due": "2026-11-02", "seen": 0}
    data["items"]["2026-11-10-old#1"] = {"box": 0, "due": "2026-11-11", "seen": 0}
    srs.save(paths, data)
    logs, log = _logs()
    cfg = cfgmod.StudyConfig(review_cards=3)
    picked = runner.schedule_reviews(
        paths, cfg, {"questions": [{}, {}]}, "2026-11-19-new", EVENING.date(), log
    )
    assert [q["key"] for q in picked] == ["2026-11-10-old#1"]
    items = srs.load(paths)["items"]
    assert "2026-11-01-gone#1" not in items
    assert {"2026-11-19-new#1", "2026-11-19-new#2"} <= set(items)
    assert logs == ["1 review card(s) from earlier days"]


def test_side_files_map_and_coverage(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = EVENING.date()
    assert (
        runner.side_files(paths, cfgmod.StudyConfig(), {}, None, [], day, print) == {}
    )
    cfg = cfgmod.StudyConfig(notes_paths=[str(tmp_path)])
    only_map = runner.side_files(paths, cfg, {}, None, [], day, print)
    assert list(only_map) == ["MAP.md", "REVISE.md"]

    rows = [
        coverage.Cover("be", "Raft", 0.99, "/n/a.md", "Raft"),
        coverage.Cover("be", "Paxos", 0.0, "", ""),
    ]
    monkeypatch.setattr(coverage, "compute", lambda *a: rows)
    logs, log = _logs()
    files = runner.side_files(paths, cfg, {}, lambda t: [], [], day, log)
    assert set(files) == {"MAP.md", "REVISE.md", "COVERAGE.md"}
    assert "Paxos" in files["COVERAGE.md"]
    assert logs == ["coverage: 1/2 concepts thin or missing in your notes"]

    def broken(*a: Any) -> Any:
        raise ValueError("index is empty")

    monkeypatch.setattr(coverage, "compute", broken)
    logs.clear()
    files = runner.side_files(paths, cfg, {}, lambda t: [], [], day, log)
    assert list(files) == ["MAP.md", "REVISE.md"]
    assert logs == ["coverage skipped: index is empty"]


def test_refresh_notes_without_folders(paths: HubPaths) -> None:
    assert (
        runner.refresh_notes(paths, cfgmod.StudyConfig(), "e", lambda t: [], print)
        is None
    )


# ------------------------------------------------------------------ write-back
def test_ensure_written_when_the_note_is_missing(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure = getattr(runner, "ensure_written", None)
    if ensure is None:
        pytest.skip("runner.ensure_written not in this version")
    notes = tmp_path / "notes"
    notes.mkdir()
    d = _pack(paths, "2026-11-19-raft")
    assert ensure(cfgmod.StudyConfig(), d, print) is False  # no notes folder
    cfg = cfgmod.StudyConfig(notes_paths=[str(notes)], notes_commit=False)
    assert ensure(cfg, d, print) is True
    written = json.loads((d / "pack.json").read_text())["notes_write"]
    assert written["status"] == "written"
    assert Path(written["file"]) == notes / "daily-study" / "2026-11-19-raft.md"
    assert ensure(cfg, d, print) is False  # already written

    missing = cfgmod.StudyConfig(notes_paths=[str(tmp_path / "gone")])
    d2 = _pack(paths, "2026-11-18-paxos")
    assert ensure(missing, d2, print) is False  # folder does not exist


# ------------------------------------------------------------------ improve
def test_improve_step_rerenders_and_rewrites_the_note(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = _pack(paths, "2026-11-19-raft", notes_write={"file": "/n/x.md"})
    plain = _pack(paths, "2026-11-18-paxos")
    focus: list[str] = []
    results = iter([(d, 0, True), (plain, 0, True), None])

    def fake_one(
        paths,
        packs,
        chat,
        writer,
        reviewer,
        focus_of,
        log,
        online=False,
        only_failed=False,
    ):  # type: ignore[no-untyped-def]
        focus.append(focus_of("backend-senior"))
        focus.append(focus_of("no-such-role"))
        return next(results)

    monkeypatch.setattr(improve, "improve_one", fake_one)
    rendered: list[Path] = []
    monkeypatch.setattr(runner, "render_pack", lambda p, h, log: rendered.append(p))
    wrote: list[tuple[str, str]] = []

    def fake_write_back(cfg, pack, day, name, log):  # type: ignore[no-untyped-def]
        wrote.append((day, name))
        return {}

    monkeypatch.setattr(runner, "write_back", fake_write_back)
    cfg = cfgmod.StudyConfig()
    assert runner.improve_step(paths, cfg, ROLES, lambda *a: "", print) is True
    assert runner.improve_step(paths, cfg, ROLES, lambda *a: "", print) is True
    assert runner.improve_step(paths, cfg, ROLES, lambda *a: "", print) is False
    assert rendered == [d, plain]
    assert wrote == [("2026-11-19", "raft")]
    assert focus[0] and focus[1] == ""


def test_improve_step_waits_outside_model_hours(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every review would be refused: no re-check (it used up a try and
    re-rendered an old pack on each tick, study.log 2026-12-09)."""
    from workgraph.agents.localmodels import hours

    called: list[str] = []
    monkeypatch.setattr(improve, "improve_one", lambda *a, **k: called.append("x"))
    monkeypatch.setattr(runner, "render_pack", lambda *a, **k: called.append("r"))
    why = "outside model hours (09:00-17:30 mon-fri; next Thu 09:00)"
    monkeypatch.setattr(hours, "closed_reason", lambda p, now=None: why)
    lines: list[str] = []
    cfg = cfgmod.StudyConfig()
    assert runner.improve_step(paths, cfg, ROLES, lambda *a: "", lines.append) is False
    assert called == [] and f"improve: waits ({why})" in lines


# ------------------------------------------------------------------ tick
class Screen:
    def __init__(self) -> None:
        self.shown: list[str] = []

    def show(self, p: Path) -> None:
        self.shown.append(p.name)

    def restore(self, p: Path) -> bool:
        return False

    def is_ours(self, p: Path) -> bool:
        return True

    def backup(self, p: Path) -> bool:
        raise AssertionError("no backup while ours")


def _tick(paths: HubPaths, scr: Screen, now: dt.datetime, **kw: Any) -> Any:
    return runner.tick(
        paths, cfgmod.StudyConfig(), now, show=scr.show, restore=scr.restore,
        is_ours=scr.is_ours, backup=scr.backup, **kw,
    )  # fmt: skip


def test_tick_pack_without_cards(paths: HubPaths) -> None:
    _pack(paths, "2026-11-19-raft")
    res = _tick(paths, Screen(), EVENING)
    assert res.action == "no-cards" and "2026-11-19-raft has no cards" in res.detail


def test_tick_resumes_at_the_same_card_and_force_next(paths: HubPaths) -> None:
    d = _pack(paths, "2026-11-19-raft")
    (d / "cards").mkdir()
    for i in (1, 2, 3):
        (d / "cards" / f"card-{i:02d}.png").write_bytes(b"p")
    st = runner.load_state(paths)
    st.update(rotation={"pack": d.name, "index": 1, "at": EVENING.isoformat()},
              showing=False)  # fmt: skip
    runner.save_state(paths, st)
    scr = Screen()
    res = _tick(paths, scr, EVENING + dt.timedelta(minutes=1))
    assert res.action == "shown" and scr.shown == ["card-02.png"]  # same card back
    res = _tick(paths, scr, EVENING + dt.timedelta(minutes=2), force_next=True)
    assert scr.shown[-1] == "card-03.png" and not res.new_pack


def test_tick_quiet_restore_without_backup(paths: HubPaths) -> None:
    st = runner.load_state(paths)
    st["showing"] = True
    runner.save_state(paths, st)
    res = _tick(paths, Screen(), dt.datetime(2026, 11, 19, 13, 0))
    assert res.action == "restored" and res.detail == "quiet: no backup to restore"
