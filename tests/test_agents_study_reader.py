# SPDX-License-Identifier: Apache-2.0
"""Large-print reader PDF: fixed big text, every card, sync-folder copies."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import diagram, reader, render, runner, screenshot
from workgraph.agents.study.markdown import to_html

FLOW = {
    "kind": "flow",
    "nodes": [{"id": "a", "label": "ATM"}, {"id": "b", "label": "Bank <core>"}],
    "edges": [{"from": "a", "to": "b", "label": "auth"}, {"from": "a"}],
}


def _pack(**extra: Any) -> dict[str, Any]:
    qs = [
        {"q": f"Q{i}?", "level": "basic", "answer_md": f"Answer {i}", "tldr": "t"}
        for i in range(3)
    ]
    return {"title": "ATM", "one_liner": "one", "questions": qs, **extra}


def test_reader_has_every_card_in_card_order() -> None:
    pack = _pack(
        notes_review=[{"file": "/n/a.md", "heading": "H", "problem": "p", "fix": "f"}],
        reviews=[{"from_title": "Raft", "q": {"q": "Old?", "answer_md": "x"}}],
    )
    out = reader.html(pack, "2026-11-20")
    assert out.count('class="card"') == len(render.cards(pack, "2026-11-20")) == 6
    assert "1/6" in out and "6/6" in out and "Fix these in your notes" in out
    assert "Spaced review · Raft" in out and "Old?" in out


def test_reader_text_never_shrinks_below_a_large_size() -> None:
    sizes = [
        int(x) for x in re.findall(r"font[-a-z]*:[^;]*?(\d+)px", reader.READER_CSS)
    ]
    assert min(sizes) >= 17  # labels; body text is larger
    assert "font:500 32px" in reader.READER_CSS
    out = reader.html(_pack(), "d", 1512, 982)
    assert "@page{size:1512px 982px;margin:0}.card{min-height:982px}" in out
    assert "<script" not in reader.html(_pack(), "d")  # nothing shrinks it


def test_diagrams_also_come_as_large_text_steps() -> None:
    steps = diagram.as_steps(FLOW)
    assert steps.count("<li>") == 1  # the edge without "to" is skipped
    assert "<b>ATM</b> → <b>Bank &lt;core&gt;</b>: auth" in steps
    seq = {"kind": "sequence", "messages": [{"from": "U", "to": "S"}]}
    assert "<b>U</b> → <b>S</b></li>" in diagram.as_steps(seq)
    table = {"kind": "table", "columns": ["a", "b"], "rows": [["1", "2"]]}
    assert diagram.as_steps(table) == diagram.render(table)
    assert diagram.as_steps(None) == diagram.as_steps({"kind": "flow"}) == ""
    both = reader.html(_pack(diagram=FLOW), "d")
    assert 'class="steps"' in both and "<svg" in both  # drawing + large steps
    tab = reader.html(_pack(diagram=table), "d")
    assert tab.count("<table") == 1  # a table is not repeated


def test_markdown_rule_is_a_line_not_dashes() -> None:
    assert to_html("a\n\n---\n\nb") == "<p>a</p>\n<hr>\n<p>b</p>"
    assert "<hr>" in to_html("* * *")
    assert "<hr>" not in to_html("- item")


def test_sync_dirs_use_icloud_when_signed_in(tmp_path: Path) -> None:
    assert reader.sync_dirs(tmp_path, []) == []
    (tmp_path / reader.ICLOUD).mkdir(parents=True)
    icloud = tmp_path / reader.ICLOUD / "Workgraph Study"
    extra = str(tmp_path / "gdrive")
    assert reader.sync_dirs(tmp_path, [extra, extra]) == [icloud, Path(extra)]


def test_export_copies_under_a_fixed_name_and_skips_bad_folders(
    tmp_path: Path,
) -> None:
    pdf = tmp_path / "study.pdf"
    pdf.write_bytes(b"%PDF-1")
    blocker = tmp_path / "file"
    blocker.write_text("x")
    good = tmp_path / "sync"
    copies = reader.export(pdf, [good, blocker / "sub"])
    assert copies == [good / reader.PDF_NAME]
    assert copies[0].read_bytes() == b"%PDF-1"
    assert not list(good.glob(".*.tmp"))


def test_print_pdf_runs_headless_print_and_reports_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake(argv: list[str], **k: Any) -> Any:
        calls.append(argv)
        out = next(a for a in argv if a.startswith("--print-to-pdf="))
        if "ok" in argv[-1]:
            Path(out.split("=", 1)[1]).write_bytes(b"%PDF")
        return subprocess.CompletedProcess(argv, 1, "", "boom\nlast line")

    monkeypatch.setattr(screenshot.subprocess, "run", fake)
    html = tmp_path / "ok.html"
    html.write_text("x")
    screenshot.print_pdf(Path("/b"), html, tmp_path / "o.pdf", tmp_path / "p")
    assert "--no-pdf-header-footer" in calls[0] and (tmp_path / "o.pdf").is_file()
    bad = tmp_path / "bad.html"
    bad.write_text("x")
    with pytest.raises(RuntimeError, match="last line"):
        screenshot.print_pdf(Path("/b"), bad, tmp_path / "x.pdf", tmp_path / "p")


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _pack_dir(paths: HubPaths) -> Path:
    d = runner.packs_dir(paths) / "2026-11-20-atm"
    d.mkdir(parents=True)
    (d / "pack.json").write_text(json.dumps(_pack()))
    return d


def test_write_reader_copies_to_configured_folders_and_sets_click_target(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import notifier

    d = _pack_dir(paths)
    sync = paths.home / "Dropbox" / "study"
    cfg = cfgmod.StudyConfig(reader_dirs=[str(sync)])
    cfgmod.save(paths, cfg)
    monkeypatch.setattr(
        screenshot, "print_pdf", lambda b, h, pdf, prof: pdf.write_bytes(b"%PDF")
    )
    logs: list[str] = []
    pdf = runner.write_reader(d, _pack(), "2026-11-20", Path("/b"), paths, logs.append)
    assert pdf == d / "study.pdf" == runner.reader_pdf(d)
    assert (sync / reader.PDF_NAME).read_bytes() == b"%PDF"
    assert notifier.target_file(paths).read_text() == f"{pdf}\n"
    assert str(sync) in logs[-1]


def test_write_reader_failure_keeps_cards(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = _pack_dir(paths)
    (d / "cards").mkdir()
    (d / "cards" / "card-01.png").write_bytes(b"png")

    def broken(*a: Any) -> None:
        raise RuntimeError("no printer")

    monkeypatch.setattr(screenshot, "print_pdf", broken)
    logs: list[str] = []
    assert runner.write_reader(d, _pack(), "d", Path("/b"), paths, logs.append) is None
    assert logs == ["large-print PDF skipped: no printer"]
    assert runner.open_target(d) == [d / "cards" / "card-01.png"]


def test_a_failed_print_keeps_the_last_good_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-15: a 120 s hang deleted the 2026-11-28 pack's only PDF."""

    def hang(argv: list[str], **k: Any) -> Any:
        out = next(a for a in argv if a.startswith("--print-to-pdf="))
        Path(out.split("=", 1)[1]).write_bytes(b"half")  # a half-written file
        raise subprocess.TimeoutExpired(argv, 120)

    monkeypatch.setattr(screenshot.subprocess, "run", hang)
    html, pdf = tmp_path / "r.html", tmp_path / "study.pdf"
    html.write_text("x")
    pdf.write_bytes(b"%PDF old")
    with pytest.raises(RuntimeError, match="hung"):
        screenshot.print_pdf(Path("/b"), html, pdf, tmp_path / "p")
    assert pdf.read_bytes() == b"%PDF old"
    assert sorted(f.name for f in tmp_path.glob("*.pdf")) == ["study.pdf"]


def test_heal_pdfs_prints_again_only_where_the_last_print_failed(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    d = _pack_dir(paths)
    good = runner.packs_dir(paths) / "2026-11-21-lru"
    good.mkdir()
    (good / "pack.json").write_text(json.dumps(_pack()))
    for x in (d, good):
        (x / "reader.html").write_text("page")
    (good / "study.pdf").write_bytes(b"%PDF")  # printed after its page
    os.utime(good / "reader.html", (1000, 1000))
    assert runner.pdf_stale(d) and not runner.pdf_stale(good)
    monkeypatch.setattr(screenshot, "find_browser", lambda: Path("/b"))
    printed: list[Path] = []

    def ok(b: Path, h: Path, pdf: Path, prof: Path) -> None:
        printed.append(pdf)
        pdf.write_bytes(b"%PDF")

    monkeypatch.setattr(screenshot, "print_pdf", ok)
    logs: list[str] = []
    assert runner.heal_pdfs(paths, logs.append) == [d]
    assert printed == [d / "study.pdf"] and not runner.pdf_stale(d)
    assert runner.heal_pdfs(paths, logs.append) == []  # nothing left to print
    assert "printing again" in logs[0]


def test_config_reader_dirs_round_trip_and_cli(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    parser = argparse.ArgumentParser()
    study_cli.add_study_parser(parser.add_subparsers(dest="cmd"))

    def run(*argv: str) -> None:
        args = parser.parse_args(["study", *argv])
        assert study_cli.cmd_study(args, paths) == 0

    run("config", "--reader-dirs", "~/Drive/Study, /tmp/x")
    assert cfgmod.load(paths).reader_dirs == ["~/Drive/Study", "/tmp/x"]
    assert '"reader": {' in capsys.readouterr().out
    run("config", "--reader-dirs", "none")
    assert cfgmod.load(paths).reader_dirs == []
