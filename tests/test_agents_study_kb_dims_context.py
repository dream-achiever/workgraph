# SPDX-License-Identifier: Apache-2.0
"""Notes index: fuller vectors without breaking an older index (kb.DIMS),
contextual retrieval (kb_context), and reranked pack passages (refs)."""

from __future__ import annotations

import array
import json
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import kb, kb_context, refs


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    home = tmp_path / "home"
    home.mkdir()
    return HubPaths(home=home)


def _quiet(_m: str) -> None:
    return None


def _notes(tmp_path: Path) -> Path:
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "ring.md").write_text(
        "# Consistent hashing\n## Trade-offs\n"
        + "virtual nodes spread keys evenly. " * 30
    )
    (notes / "raft.md").write_text(
        "# Raft\n## Trade-offs\n" + "leader election needs a quorum. " * 30
    )
    return notes


class _Embed:
    def __init__(self) -> None:
        self.inputs: list[str] = []

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.inputs += texts
        return [[1.0 if "hash" in t.lower() else 0.5] + [0.1] * 1100 for t in texts]


def _old_256_index(paths: HubPaths) -> None:
    d = kb.kb_dir(paths)
    d.mkdir(parents=True)
    chunks = [{"file": "/n/a.md", "heading": "Raft", "text": "leader election"}]
    meta = {"files": {}, "chunks": chunks, "model": "e", "dims": 256}
    (d / "index.json").write_text(json.dumps(meta))
    (d / "vectors.f32").write_bytes(array.array("f", [1.0] + [0.0] * 255).tobytes())


def test_new_index_is_built_at_full_size_with_a_context_line(
    paths: HubPaths, tmp_path: Path
) -> None:
    embed = _Embed()
    kb.build(paths, [_notes(tmp_path)], set(), "e", embed, _quiet)
    meta, vecs = kb.load_index(paths)
    assert meta["dims"] == kb.DIMS == 1024
    assert len(vecs) == len(meta["chunks"]) * 1024
    ctx = {Path(k).name: v for k, v in meta["contexts"].items()}
    assert ctx == {"ring.md": "Consistent hashing", "raft.md": "Raft"}
    assert all(i.startswith(("Consistent hashing\n", "Raft\n")) for i in embed.inputs)
    assert all(
        c["text"] and "Consistent hashing\n" not in c["text"] for c in meta["chunks"]
    )


def test_an_older_256_index_still_searches_and_keeps_its_size(paths: HubPaths) -> None:
    _old_256_index(paths)
    meta, vecs = kb.load_index(paths)
    assert kb.dims_of(meta) == 256 and len(vecs) == 256
    hits = kb.search(paths, "raft leader", lambda t: [[1.0] + [0.0] * 1023], k=1)
    assert hits and hits[0].file == "/n/a.md" and hits[0].score > 0.9


def test_an_index_saved_without_dims_is_read_at_its_real_size(paths: HubPaths) -> None:
    d = kb.kb_dir(paths)
    d.mkdir(parents=True)
    chunks = [{"file": "/n/a.md", "heading": "h", "text": "t"}] * 2
    (d / "index.json").write_text(json.dumps({"files": {}, "chunks": chunks}))
    (d / "vectors.f32").write_bytes(array.array("f", [0.5] * 2048).tobytes())
    meta, _ = kb.load_index(paths)
    assert len(meta["chunks"]) == 2 and kb.dims_of(meta) == 1024


def test_budgeted_build_keeps_the_old_size_and_full_build_resizes(
    paths: HubPaths, tmp_path: Path
) -> None:
    notes = _notes(tmp_path)
    kb.build(paths, [notes], set(), "e", _Embed(), _quiet)
    d = kb.kb_dir(paths)
    meta = json.loads((d / "index.json").read_text())
    # pretend it is an older 256 index of the same files
    vecs = array.array("f", [0.1] * (len(meta["chunks"]) * 256))
    (d / "vectors.f32").write_bytes(vecs.tobytes())
    meta["dims"] = 256
    (d / "index.json").write_text(json.dumps(meta))
    (notes / "new.md").write_text("# Kafka\n" + "offsets are kept per partition. " * 30)
    kb.build(paths, [notes], set(), "e", _Embed(), _quiet, max_new=50)
    assert kb.load_index(paths)[0]["dims"] == 256  # a tick never mixes sizes
    kb.build(paths, [notes], set(), "e", _Embed(), _quiet)  # daily: no resize
    assert kb.load_index(paths)[0]["dims"] == 256
    logs: list[str] = []
    kb.build(paths, [notes], set(), "e", _Embed(), logs.append, resize=True)
    meta2, vecs2 = kb.load_index(paths)
    assert meta2["dims"] == 1024 and len(vecs2) == len(meta2["chunks"]) * 1024
    assert any("256 -> 1024" in m for m in logs)


def test_model_context_is_used_once_per_changed_file(
    paths: HubPaths, tmp_path: Path
) -> None:
    calls: list[str] = []

    def chat(model: str, system: str, user: str, n: int) -> str:
        calls.append(user)
        return "This document: How consistent hashing spreads keys over cache nodes."

    ctx = kb_context.summarizer(chat, "w", _quiet)
    notes = _notes(tmp_path)
    kb.build(paths, [notes], set(), "e", _Embed(), _quiet, context=ctx)
    assert len(calls) == 2
    meta, _ = kb.load_index(paths)
    assert set(meta["contexts"].values()) == {
        "How consistent hashing spreads keys over cache nodes."
    }
    kb.build(paths, [notes], set(), "e", _Embed(), _quiet, context=ctx)
    assert len(calls) == 2  # unchanged files keep their line
    assert kb.load_index(paths)[0]["contexts"] == meta["contexts"]


def test_summarizer_falls_back_to_the_title() -> None:
    def broken(*a: object) -> str:
        raise RuntimeError("down")

    assert (
        kb_context.summarizer(broken, "w", _quiet)("/x/a.md", "# Raft\ntext") == "Raft"
    )
    short = kb_context.summarizer(lambda *a: "ok", "w", _quiet)
    assert short("/x/my-raft_notes.md", "no heading") == "my raft notes"
    html = "<html><title>CAP &amp; PACELC</title><body>x</body></html>"
    assert kb_context.title_of("/x/p.html", html) == "CAP &amp; PACELC"


# ------------------------------------------------------- reranked passages
def _docs() -> list[refs.Doc]:
    text = (
        "## Mod N\nhashing keys with mod n moves keys when nodes change.\n\n"
        "## Ring\nconsistent hashing keys stay put: only neighbours move.\n"
    )
    return [refs.Doc(title="Hashing", url="https://e.org/h", text=text, tier="expert")]


def test_passages_follow_the_reranker_and_survive_its_failure() -> None:
    docs = _docs()
    plain = refs.passages(docs, "hashing keys", k=2)
    assert len(plain) == 2

    def prefer_ring(query: str, texts: list[str]) -> list[float]:
        return [1.0 if "Ring" in t else 0.0 for t in texts]

    got = refs.passages(docs, "hashing keys", k=2, rerank=prefer_ring)
    assert "Ring" in got[0]["title"] and got[0]["id"] == "R1"

    logs: list[str] = []

    def broken(query: str, texts: list[str]) -> list[float]:
        raise OSError("server down")

    same = refs.passages(docs, "hashing keys", k=2, rerank=broken, log=logs.append)
    assert [p["title"] for p in same] == [p["title"] for p in plain]
    assert logs and "rerank skipped" in logs[0]


def test_a_smaller_model_gives_a_smaller_index_not_a_broken_one(
    paths: HubPaths, tmp_path: Path
) -> None:
    def embed768(texts: list[str]) -> list[list[float]]:  # e.g. nomic-embed-text
        return [[1.0] + [0.0] * 767 for _ in texts]

    kb.build(paths, [_notes(tmp_path)], set(), "nomic", embed768, _quiet)
    meta, vecs = kb.load_index(paths)
    assert meta["chunks"] and meta["dims"] == 768
    assert len(vecs) == len(meta["chunks"]) * 768
    assert kb.search(paths, "raft", embed768, k=1)
