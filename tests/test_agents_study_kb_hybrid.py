# SPDX-License-Identifier: Apache-2.0
"""Hybrid notes search (ADR-0093 §2): RRF, FTS5 side file, rerank, extraction."""

from __future__ import annotations

import array
import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.localmodels.runtime import ModelRuntimeError
from workgraph.agents.study import kb, kb_extract, kb_fts, kb_fusion, kb_rerank


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _quiet(msg: str) -> None:
    return None


# ------------------------------------------------------------------ fusion
def test_rrf_math() -> None:
    got = kb_fusion.rrf([["a", "b"], ["b", "c"]], k=60)
    assert got["a"] == pytest.approx(1 / 61)
    assert got["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert got["c"] == pytest.approx(1 / 62)
    assert kb_fusion.rrf([["a", "a"]])["a"] == pytest.approx(1 / 61)
    order = kb_fusion.fused_order([["a", "b"], ["b", "c"]])
    assert [x for x, _ in order] == ["b", "a", "c"]
    bonus = kb_fusion.fused_order([["a", "b"], ["b", "c"]], bonus={"c": 1.0})
    assert bonus[0][0] == "c"
    with pytest.raises(ValueError):
        kb_fusion.rrf([["a"]], k=-1)


# ------------------------------------------------------------------ fts
def _one_dim_embed(texts: list[str]) -> list[list[float]]:
    """Every text points the same way except 'consensus': dense ties; the
    word 'zookeeper' is invisible to the dense side."""
    pad = [0.0] * (kb.DIMS - 2)
    return [
        [1.0, 0.0, *pad] if "consensus" in t.lower() else [0.0, 1.0, *pad]
        for t in texts
    ]


def _notes(tmp_path: Path) -> Path:
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "a.md").write_text("# Consensus\nconsensus protocols overview " * 5)
    for n in range(6):
        (notes / f"f{n}.md").write_text(f"# Topic {n}\nunrelated filler text {n} " * 5)
    (notes / "zk.md").write_text("# Coordination\nZooKeeper ensembles and znodes " * 5)
    return notes


def test_fts_is_built_and_finds_keyword_only_match(
    paths: HubPaths, tmp_path: Path
) -> None:
    if not kb_fts.available():
        pytest.skip("no FTS5 in this sqlite")
    notes = _notes(tmp_path)
    kb.build(paths, [notes], set(), "e", _one_dim_embed, _quiet)
    d = kb.kb_dir(paths)
    assert (d / kb_fts.FILE).is_file()
    hits = kb.search(paths, "consensus zookeeper", _one_dim_embed, k=2)
    names = [Path(h.file).name for h in hits]
    assert "zk.md" in names and "a.md" in names


def test_old_index_gets_fts_lazily_without_embedding(
    paths: HubPaths, tmp_path: Path
) -> None:
    if not kb_fts.available():
        pytest.skip("no FTS5 in this sqlite")
    d = kb.kb_dir(paths)
    d.mkdir(parents=True)
    chunks = [
        {"file": "/n/a.md", "heading": "Raft", "text": "leader election terms"},
        {"file": "/n/b.md", "heading": "Kafka", "text": "partitions offsets"},
    ]
    (d / "index.json").write_text(json.dumps({"files": {}, "chunks": chunks}))
    vecs = array.array("f", [1.0] + [0.0] * (kb.DIMS - 1)) * 2
    (d / "vectors.f32").write_bytes(vecs.tobytes())
    calls: list[list[str]] = []

    def embed(texts: list[str]) -> list[list[float]]:
        calls.append(texts)
        return [[1.0] + [0.0] * (kb.DIMS - 1) for _ in texts]

    hits = kb.search(paths, "kafka offsets", embed, k=1)
    assert calls == [["kafka offsets"]]  # only the query was embedded
    assert (d / kb_fts.FILE).is_file()
    assert hits[0].file == "/n/b.md"


def test_search_falls_back_without_fts(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kb_fts, "available", lambda: False)
    notes = _notes(tmp_path)
    kb.build(paths, [notes], set(), "e", _one_dim_embed, _quiet)
    assert not (kb.kb_dir(paths) / kb_fts.FILE).exists()
    hits = kb.search(paths, "consensus", _one_dim_embed, k=1)
    assert Path(hits[0].file).name == "a.md"


def test_match_query_quotes_words() -> None:
    assert kb_fts.match_query(["c++", 'a"b', "c++"]) == '"c++" OR "ab"'
    assert kb_fts.match_query([]) == ""


# ------------------------------------------------------------------ rerank
def test_server_reranker_parses_results_and_is_loopback_only() -> None:
    seen: dict[str, Any] = {}

    def post(url: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        seen.update(url=url, body=body)
        return {"results": [{"index": 1, "relevance_score": 0.9},
                            {"index": 0, "relevance_score": 0.1}]}  # fmt: skip

    rr = kb_rerank.server_reranker("127.0.0.1:8080", "m", post=post)
    assert rr("q", ["a", "b"]) == [0.1, 0.9]
    assert seen["url"] == "http://127.0.0.1:8080/v1/rerank"
    assert seen["body"] == {"model": "m", "query": "q", "documents": ["a", "b"]}
    with pytest.raises(ModelRuntimeError):
        kb_rerank.server_reranker("http://example.com:8080")


def test_model_reranker_and_apply() -> None:
    def chat(model: str, system: str, user: str, n: int) -> str:
        return "9" if "good" in user else "2 points"

    rr = kb_rerank.model_reranker(chat, "m")
    assert rr("q", ["bad", "good"]) == [2.0, 9.0]
    assert kb_rerank.apply(rr, "q", ["bad", "good"], _quiet) == [1, 0]

    def broken(q: str, docs: Any) -> list[float]:
        raise RuntimeError("down")

    logs: list[str] = []
    assert kb_rerank.apply(broken, "q", ["a", "b"], logs.append) == [0, 1]
    assert "rerank skipped" in logs[0]
    assert kb_rerank.from_config("off") is None
    assert kb_rerank.from_config("model") is None  # no chat: off
    with pytest.raises(ValueError):
        kb_rerank.from_config("server", "")


def test_search_applies_reranker(paths: HubPaths, tmp_path: Path) -> None:
    notes = _notes(tmp_path)
    kb.build(paths, [notes], set(), "e", _one_dim_embed, _quiet)

    def prefer_zk(q: str, docs: Any) -> list[float]:
        return [1.0 if "ZooKeeper" in d else 0.0 for d in docs]

    hits = kb.search(paths, "consensus", _one_dim_embed, k=1, rerank=prefer_zk)
    assert Path(hits[0].file).name == "zk.md"


# ------------------------------------------------------------------ extraction
class _Done:
    def __init__(self, stdout: str = "") -> None:
        self.stdout, self.returncode = stdout, 0


def test_pdf_uses_pdftotext_then_skips_without_tools(tmp_path: Path) -> None:
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF")
    argv: list[list[str]] = []

    def run(a: list[str], **kw: Any) -> _Done:
        argv.append(a)
        return _Done("page text")

    def which(n: str) -> str | None:
        return "/bin/pdftotext" if n == "pdftotext" else None

    assert kb_extract.pdf(pdf, run, which) == "page text"
    assert argv[0][:2] == ["/bin/pdftotext", "-layout"]
    logs: list[str] = []
    assert kb_extract.pdf(pdf, run, lambda n: None, logs.append) in ("",)
    assert not kb_extract.can_read(".pdf", lambda n: None)
    assert kb_extract.can_read(".pdf", which)


def test_pdf_docling_failure_falls_back(tmp_path: Path) -> None:
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF")

    def run(a: list[str], **kw: Any) -> _Done:
        if "convert" in a:
            raise subprocess.CalledProcessError(1, a)
        return _Done("from pdftotext")

    assert kb_extract.pdf(pdf, run, lambda n: f"/bin/{n}") == "from pdftotext"


def test_epub_reads_spine_order(tmp_path: Path) -> None:
    book = tmp_path / "b.epub"
    with zipfile.ZipFile(book, "w") as z:
        z.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="OEBPS/c.opf"/>'
            "</rootfiles></container>",
        )
        z.writestr(
            "OEBPS/c.opf",
            '<package><manifest><item id="a" href="a.xhtml"/>'
            '<item id="b" href="b.xhtml"/></manifest>'
            '<spine><itemref idref="b"/><itemref idref="a"/></spine></package>',
        )
        z.writestr("OEBPS/a.xhtml", "<h1>Second</h1><p>two</p>")
        z.writestr("OEBPS/b.xhtml", "<h1>First</h1><p>one</p>")
    text = kb_extract.epub(book, kb.html_to_text)
    assert text.index("First") < text.index("Second")
    bad = tmp_path / "bad.epub"
    bad.write_text("not a zip")
    assert kb_extract.epub(bad, kb.html_to_text) == ""


def test_html_falls_back_without_trafilatura() -> None:
    out = kb_extract.html("<h1>T</h1><p>body</p>", kb.html_to_text)
    assert "T" in out and "body" in out


def test_discover_includes_epub_and_talks(paths: HubPaths, tmp_path: Path) -> None:
    notes = tmp_path / "n"
    notes.mkdir()
    (notes / "a.md").write_text("x")
    (notes / "b.epub").write_bytes(b"x")
    (notes / "c.bin").write_bytes(b"x")
    names = {p.name for p in kb.discover([notes], set())}
    assert names == {"a.md", "b.epub"}
    talks = kb.talks_dir(paths)
    talks.mkdir(parents=True)
    assert kb.index_roots(paths, [notes]) == [notes, talks]


def test_epub_member_is_read_capped_not_inflated(tmp_path, monkeypatch):
    """A huge chapter (zip bomb) is read only up to the remaining budget."""
    import zipfile

    from workgraph.agents.study import kb_extract

    book = tmp_path / "bomb.epub"
    with zipfile.ZipFile(book, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.xhtml", "<p>" + "x" * 5_000_000 + "</p>")
        z.writestr("b.xhtml", "<p>second chapter</p>")
    monkeypatch.setattr(kb_extract, "EPUB_MAX_BYTES", 1000)
    seen: list[int] = []

    def html(raw: str) -> str:
        seen.append(len(raw))
        return raw

    out = kb_extract.epub(book, html)
    assert seen == [1000]  # first chapter cut at the cap, second never read
    assert "second chapter" not in out
