# SPDX-License-Identifier: Apache-2.0
"""Every pack lists the pages from your bookmarks behind it, in the note (md),
the page and the PDF reader alike; search hits are not "your" reading."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.study import notes_out, reader, refs, render

PACK = {
    "concept": "Consistent hashing",
    "title": "Consistent hashing",
    "questions": [],
    "reading": [
        {"title": "Consistent Hashing Explained", "url": "https://a.example/ch"},
    ],
}


def test_reading_keeps_chosen_pages_not_search_hits() -> None:
    docs = [
        refs.Doc(
            "Wikipedia: Consistent hashing",
            "https://en.wikipedia.org/wiki/Consistent_hashing",
            "basic",
            "x",
        ),
        refs.Doc("arXiv: A ring", "https://arxiv.org/abs/1", "expert", "x"),
        refs.Doc("Explained", "https://a.example/ch", "expert", "x"),
        refs.Doc("Explained again", "https://a.example/ch", "expert", "x"),
        refs.Doc("Plain http", "http://b.example/x", "expert", "x"),
    ]
    assert refs.reading(docs) == [{"title": "Explained", "url": "https://a.example/ch"}]


def test_reading_shows_in_md_page_and_pdf(tmp_path: Path) -> None:
    md = notes_out.note_markdown(PACK, "2026-12-03", tmp_path)
    assert "## Learn it from your bookmarks" in md
    assert "[Consistent Hashing Explained](https://a.example/ch)" in md
    for html in (render.page(PACK, "2026-12-03"), reader.html(PACK, "2026-12-03")):
        assert "Learn it from your bookmarks" in html
        assert 'href="https://a.example/ch"' in html


def test_no_reading_no_heading(tmp_path: Path) -> None:
    pack = {k: v for k, v in PACK.items() if k != "reading"}
    assert "Learn it from" not in notes_out.note_markdown(pack, "d", tmp_path)
    assert "Learn it from" not in reader.html(pack, "d")


def test_republish_copies_the_changed_pack_pdf(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from workgraph.agents.context import HubPaths
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study import runner

    calls: list[object] = []
    monkeypatch.setattr(runner, "render_pack", lambda *a, **k: calls.append("render"))
    monkeypatch.setattr(runner, "write_back", lambda *a, **k: calls.append("note"))
    monkeypatch.setattr(
        runner, "publish_pdfs", lambda p, c, log, packs=None: calls.append(packs)
    )
    paths = HubPaths(home=tmp_path)
    d = tmp_path / "2026-12-02-x"
    pack = {"notes_write": {"file": "x.md"}}
    runner.republish(paths, cfgmod.load(paths), d, pack, lambda _m: None)
    assert calls == ["render", "note", [d]]

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("git refused")

    monkeypatch.setattr(runner, "publish_pdfs", boom)
    logs: list[str] = []
    runner.republish(paths, cfgmod.load(paths), d, pack, logs.append)  # no raise
    assert any("not saved to the notes" in m for m in logs)
