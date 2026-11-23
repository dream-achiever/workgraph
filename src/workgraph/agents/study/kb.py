# SPDX-License-Identifier: Apache-2.0
"""The developer's own notes as a searchable knowledge base (local embeddings).

Text files (Markdown, plain text, HTML) under the configured folders are cut
into heading-sized chunks and embedded with the local embedding model. The
index lives in ``~/.agents/study/kb/`` (``index.json`` + ``vectors.f32``) and is
rebuilt incrementally: chunks of unchanged files keep their vectors. Vectors
are cut to ``DIMS`` (Matryoshka-style models keep most quality) and normalised,
so search is a dot product in pure Python.
"""

from __future__ import annotations

import array
import contextlib
import hashlib
import json
import math
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import study_dir

TEXT_EXT = {".md", ".markdown", ".txt", ".html", ".htm"}
SKIP_DIRS = {
    ".git",
    "node_modules",
    "graphify-out",
    ".codegraph",
    ".venv",
    "__pycache__",
    ".idea",
}
MAX_FILE_BYTES = 6_000_000
CHUNK_CHARS = 1600
DIMS = 256
BATCH = 32

Embed = Callable[[list[str]], list[list[float]]]
Log = Callable[[str], None]


@dataclass(frozen=True)
class Hit:
    file: str
    heading: str
    text: str
    score: float


# ---------------------------------------------------------------- text extraction
class _HtmlText(HTMLParser):
    """HTML to text with ``#`` markers for h1-h3 so chunks follow headings."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "svg", "noscript"):
            self.skip += 1
        elif tag in ("h1", "h2", "h3"):
            self.out.append("\n" + "#" * int(tag[1]) + " ")
        elif tag in ("p", "div", "li", "tr", "br", "pre", "h4", "h5", "section"):
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "svg", "noscript") and self.skip:
            self.skip -= 1
        elif tag in ("h1", "h2", "h3"):
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data)


def html_to_text(raw: str) -> str:
    parser = _HtmlText()
    parser.feed(raw)
    return "".join(parser.out)


def file_text(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() in (".html", ".htm"):
        raw = html_to_text(raw)
    return re.sub(r"[ \t]+\n", "\n", re.sub(r"\n{3,}", "\n\n", raw))


def chunks(text: str) -> Iterator[tuple[str, str]]:
    """(heading path, text) pieces of at most ``CHUNK_CHARS``."""
    trail: list[str] = []
    buf: list[str] = []

    def flush() -> Iterator[tuple[str, str]]:
        body = "\n".join(buf).strip()
        buf.clear()
        heading = " > ".join(trail)
        while len(body) > 40:
            piece, body = body[:CHUNK_CHARS], body[CHUNK_CHARS:]
            if body:  # do not cut a word in two
                cut = piece.rfind("\n", CHUNK_CHARS // 2)
                cut = cut if cut > 0 else piece.rfind(" ", CHUNK_CHARS // 2)
                if cut > 0:
                    piece, body = piece[:cut], piece[cut:] + body
            yield heading, piece.strip()

    for line in text.split("\n"):
        m = re.match(r"^(#{1,4})\s+(.+?)\s*#*$", line)
        if m:
            yield from flush()
            level = len(m.group(1))
            trail[:] = [*trail[: level - 1], m.group(2).strip()[:80]]
            continue
        buf.append(line)
        if sum(len(b) for b in buf) > CHUNK_CHARS * 3:
            yield from flush()
    yield from flush()


# ---------------------------------------------------------------- index
def kb_dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "kb"


def discover(roots: list[Path], exclude: set[Path]) -> list[Path]:
    found = []
    for root in roots:
        if root.is_file():
            found.append(root)
            continue
        for p in sorted(root.rglob("*")):
            if any(part in SKIP_DIRS for part in p.relative_to(root).parts[:-1]):
                continue
            if any(p.is_relative_to(e) for e in exclude):
                continue
            if (
                p.is_file()
                and p.suffix.lower() in TEXT_EXT
                and p.stat().st_size <= MAX_FILE_BYTES
            ):
                found.append(p)
    return found


def _norm(v: list[float]) -> list[float]:
    v = v[:DIMS]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _stamp(p: Path) -> str:
    st = p.stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


def _empty() -> tuple[dict[str, Any], array.array[float]]:
    return {"files": {}, "chunks": [], "model": ""}, array.array("f")


def _read_pair(
    meta_f: Path, vec_f: Path
) -> tuple[dict[str, Any], array.array[float]] | None:
    """The index when ``meta_f`` and ``vec_f`` agree, else None."""
    try:
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        vecs: array.array[float] = array.array("f")
        vecs.frombytes(vec_f.read_bytes())
    except (OSError, ValueError):
        return None
    if (
        not isinstance(meta, dict)
        or not isinstance(meta.get("chunks"), list)
        or not isinstance(meta.get("files", {}), dict)
        or not all(
            isinstance(c, dict) and {"file", "heading", "text"} <= c.keys()
            for c in meta["chunks"]
        )
    ):
        return None
    meta.setdefault("files", {})
    if len(vecs) != len(meta["chunks"]) * DIMS:
        return None
    return meta, vecs


def load_index(paths: HubPaths) -> tuple[dict[str, Any], array.array[float]]:
    d = kb_dir(paths)
    meta_f, vec_f = d / "index.json", d / "vectors.f32"
    if not meta_f.is_file() or not vec_f.is_file():
        return _empty()
    for attempt in range(3):  # a writer swaps the two files one after the other
        pair = _read_pair(meta_f, vec_f)
        if pair is not None:
            return pair
        # a crash between the two swaps leaves the new metadata in the .tmp file
        pair = _read_pair(d / "index.json.tmp", vec_f)
        if pair is not None:
            return pair
        if attempt < 2:
            time.sleep(0.3)
    return _empty()


class IndexBusy(RuntimeError):
    """Another process is building the notes index right now."""


@contextlib.contextmanager
def _writer_lock(d: Path) -> Iterator[None]:
    """One index writer at a time (an OS lock: freed even if the process dies)."""
    import fcntl

    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / ".build.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise IndexBusy(
                "another notes index build is running; it saves progress, "
                "try again when it ends"
            ) from exc
        yield
    finally:
        os.close(fd)


CHECKPOINT_CHUNKS = 400  # save progress this often so a killed run loses little


def _save(d: Path, meta: dict[str, Any], vecs: array.array[float]) -> None:
    d.mkdir(parents=True, exist_ok=True)
    vtmp, mtmp = d / "vectors.f32.tmp", d / "index.json.tmp"
    vtmp.write_bytes(vecs.tobytes())
    mtmp.write_text(json.dumps(meta), encoding="utf-8")
    vtmp.replace(d / "vectors.f32")
    mtmp.replace(d / "index.json")


def changed_files(paths: HubPaths, roots: list[Path], exclude: set[Path]) -> list[Path]:
    """Notes files that are new or changed since the index was built (stat only)."""
    meta_f = kb_dir(paths) / "index.json"
    known: dict[str, str] = {}
    if meta_f.is_file():
        try:
            raw: Any = json.loads(meta_f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        files = raw.get("files") if isinstance(raw, dict) else None
        known = files if isinstance(files, dict) else {}
    found = discover(roots, exclude)
    gone = set(known) - {str(p) for p in found}
    out = [p for p in found if known.get(str(p)) != _stamp(p)]
    return out + [Path(g) for g in sorted(gone)]


def build(
    paths: HubPaths,
    roots: list[Path],
    exclude: set[Path],
    model: str,
    embed: Embed,
    log: Log,
    max_new: int | None = None,
) -> dict[str, int]:
    """Bring the index up to date; returns counts.

    Changed files are re-embedded in batches across files; a file's new chunks
    replace its old ones only when all of them are embedded. Progress is saved
    every ``CHECKPOINT_CHUNKS``. With ``max_new`` at most that many chunks are
    embedded (whole files); the rest keep their old chunks until the next run.
    Raises :class:`IndexBusy` while another process builds the index.
    """
    with _writer_lock(kb_dir(paths)):
        return _build(paths, roots, exclude, model, embed, log, max_new)


def _build(
    paths: HubPaths,
    roots: list[Path],
    exclude: set[Path],
    model: str,
    embed: Embed,
    log: Log,
    max_new: int | None,
) -> dict[str, int]:
    old, old_vecs = load_index(paths)
    if old.get("model") != model:
        old, old_vecs = {"files": {}, "chunks": [], "model": model}, array.array("f")
    by_file: dict[str, list[int]] = {}
    for i, c in enumerate(old["chunks"]):
        by_file.setdefault(c["file"], []).append(i)
    files: dict[str, str] = {}
    chunks_out: list[dict[str, str]] = []
    vecs: array.array[float] = array.array("f")

    def keep_old(key: str) -> None:
        for i in by_file.get(key, []):
            chunks_out.append(old["chunks"][i])
            vecs.extend(old_vecs[i * DIMS : (i + 1) * DIMS])
        if key in old["files"] and key in by_file:
            files[key] = old["files"][key]

    # a notes folder that is not there right now (an unplugged drive, a sync
    # folder not mounted): its files are outside every root and missing on
    # disk; keep their chunks instead of embedding them all again later
    resolved = [r.expanduser() for r in roots] + [
        r.expanduser().resolve() for r in roots
    ]
    for key in list(by_file):
        p = Path(key)
        if not p.exists() and not any(p.is_relative_to(r) for r in resolved):
            keep_old(key)
    todo: list[tuple[str, str, list[dict[str, str]]]] = []
    reused = 0
    for p in discover(roots, exclude):
        key, stamp = str(p), _stamp(p)
        if old["files"].get(key) == stamp and key in by_file:
            keep_old(key)
            reused += 1
            continue
        try:
            text = file_text(p)
        except OSError:
            continue
        pieces = [{"file": key, "heading": h, "text": b} for h, b in chunks(text)]
        todo.append((key, stamp, pieces))
    budget = sum(len(t[2]) for t in todo) if max_new is None else max_new
    chosen: list[tuple[str, str, list[dict[str, str]]]] = []
    used = 0
    for item in todo:
        if chosen and used + len(item[2]) > budget:
            keep_old(item[0])  # deferred: old chunks stay searchable
            continue
        chosen.append(item)
        used += len(item[2])
    total = used
    d = kb_dir(paths)
    queue = [(key, c) for key, _, pieces in chosen for c in pieces]
    stamps = {key: stamp for key, stamp, _ in chosen}
    left = {key: len(pieces) for key, _, pieces in chosen}
    for key in [k for k, n in left.items() if n == 0]:
        files[key] = stamps[key]  # a file with no text: nothing to embed
    ready: dict[str, list[tuple[dict[str, str], list[float]]]] = {}
    since_save = embedded = 0
    meta: dict[str, Any] = {}
    for start in range(0, len(queue), BATCH):
        batch = queue[start : start + BATCH]
        inputs = [f"{c['heading']}\n{c['text']}"[:2000] for _, c in batch]
        out = embed(inputs)
        if len(out) != len(batch):
            raise RuntimeError("embedding model returned a wrong number of vectors")
        for (key, c), v in zip(batch, out, strict=True):
            ready.setdefault(key, []).append((c, _norm(v)))
            left[key] -= 1
            if left[key] == 0:
                for chunk, vec in ready.pop(key):
                    chunks_out.append(chunk)
                    vecs.extend(vec)
                files[key] = stamps[key]
        embedded += len(batch)
        since_save += len(batch)
        if since_save >= CHECKPOINT_CHUNKS:
            log(f"  embedded {embedded}/{total} new chunks (saved)")
            meta = {"files": files, "chunks": chunks_out, "model": model, "dims": DIMS}
            _save(d, meta, vecs)
            since_save = 0
    meta = {"files": files, "chunks": chunks_out, "model": model, "dims": DIMS}
    _save(d, meta, vecs)
    return {
        "files": len(files),
        "reused": reused,
        "embedded": embedded,
        "deferred": len(todo) - len(chosen),
        "chunks": len(chunks_out),
    }


LEX_WEIGHT = 0.15  # hybrid search: dense similarity + this x keyword match
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "the",
        "of",
        "for",
        "to",
        "in",
        "on",
        "with",
        "how",
        "what",
        "why",
        "when",
        "does",
        "do",
        "is",
        "are",
        "vs",
        "versus",
        "design",
        "system",
        "systems",
        "using",
        "use",
    ]
)


def terms(query: str) -> list[str]:
    """Query words that carry meaning (for the keyword part of the score)."""
    words = re.findall(r"[a-z0-9][a-z0-9+#.-]*", query.lower())
    return [w.strip(".-") for w in words if len(w) > 2 and w not in _STOP]


def lexical(words: list[str], heading: str, text: str) -> float:
    """0..1: share of ``words`` in the heading (full) or only the text (half)."""
    if not words:
        return 0.0
    head, body = heading.lower(), text.lower()
    got = 0.0
    for w in words:
        pat = re.compile(rf"(?<![a-z0-9]){re.escape(w)}")
        got += 1.0 if pat.search(head) else 0.5 if pat.search(body) else 0.0
    return got / len(words)


def search(
    paths: HubPaths, query: str, embed: Embed, k: int = 6, per_file: int = 2
) -> list[Hit]:
    meta, vecs = load_index(paths)
    if not meta["chunks"]:
        return []
    got = embed([query])
    if not got or not got[0]:
        return []
    q = _norm(got[0])
    words = terms(query)
    dense = []
    for i in range(len(meta["chunks"])):
        row = vecs[i * DIMS : (i + 1) * DIMS]
        dense.append((sum(a * b for a, b in zip(q, row, strict=False)), i))
    dense.sort(reverse=True)
    scored = []
    for d, i in dense[: max(200, k * 20)]:  # rerank the dense top with keywords
        c = meta["chunks"][i]
        scored.append((d + LEX_WEIGHT * lexical(words, c["heading"], c["text"]), i))
    scored.sort(reverse=True)
    hits: list[Hit] = []
    seen: dict[str, int] = {}
    texts: set[str] = set()
    for score, i in scored:
        c = meta["chunks"][i]
        digest = hashlib.sha1(c["text"][:300].encode()).hexdigest()
        if seen.get(c["file"], 0) >= per_file or digest in texts:
            continue  # near-identical copies of a note live in several files
        seen[c["file"]] = seen.get(c["file"], 0) + 1
        texts.add(digest)
        hits.append(Hit(c["file"], c["heading"], c["text"], round(score, 3)))
        if len(hits) >= k:
            break
    return hits
