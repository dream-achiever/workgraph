# SPDX-License-Identifier: Apache-2.0
"""Keyword (BM25) side of the notes index: a SQLite FTS5 file (ADR-0093 §2).

Dense vectors find chunks that mean the same thing; they miss exact names
(``RAFT``, ``ZooKeeper``, ``P99``, an error code) the embedding model blurs.
FTS5 with the porter tokenizer finds those. The table ``kb_dir/fts.sqlite``
holds one row per chunk (``rowid`` = chunk position in ``index.json``) with
the heading and text. It records the ``index.json`` it was built from
(``stamp``); when that differs (an index written before this file existed, a
build that stopped) it is rebuilt from the stored chunks, without embedding.

Python's ``sqlite3`` may be compiled without FTS5: :func:`available` then
returns False and search falls back to the dense + keyword-bonus ranking.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from workgraph import state as _state

FILE = "fts.sqlite"
HEADING_WEIGHT = 2.0  # bm25 column weights: a word in the heading counts double
_available: list[bool] = []


def available() -> bool:
    """Is FTS5 compiled into this Python's SQLite? (checked once)"""
    if not _available:
        ok = False
        try:
            con = _state.connect(":memory:", wal=False, timeout_s=5)
            try:
                # ``pragma compile_options`` lists ENABLE_FTS5 on a normal
                # build, but a build with FTS5 as a loadable extension does
                # not: creating a table is the proof either way
                con.execute("create virtual table t using fts5(x)")
                ok = True
            finally:
                con.close()
        except sqlite3.Error:
            ok = False
        _available.append(ok)
    return _available[0]


def stamp(meta_f: Path, n_chunks: int) -> str:
    """Which ``index.json`` (size, mtime, chunk count) an FTS file matches."""
    try:
        st = meta_f.stat()
    except OSError:
        return f"missing:{n_chunks}"
    return f"{st.st_size}:{st.st_mtime_ns}:{n_chunks}"


@contextlib.contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    con = _state.connect(path, wal=False, timeout_s=5)  # renamed over: no WAL
    try:
        yield con
    finally:
        con.close()


def write(d: Path, chunks: Sequence[dict[str, Any]], tag: str) -> bool:
    """Build ``d/fts.sqlite`` from ``chunks`` (atomic replace); False without FTS5."""
    if not available():
        return False
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{FILE}.{os.getpid()}.tmp"
    tmp.unlink(missing_ok=True)
    try:
        with _connect(tmp) as con:
            con.execute(
                "create virtual table chunks using "
                "fts5(heading, text, tokenize='porter unicode61')"
            )
            con.execute("create table meta (key text primary key, value text)")
            con.executemany(
                "insert into chunks(rowid, heading, text) values (?, ?, ?)",
                (
                    (i, str(c.get("heading") or ""), str(c.get("text") or ""))
                    for i, c in enumerate(chunks)
                ),
            )
            con.execute("insert into meta values ('stamp', ?)", (tag,))
            con.commit()
        tmp.replace(d / FILE)
    except (sqlite3.Error, OSError):
        tmp.unlink(missing_ok=True)
        return False
    return True


def current(d: Path) -> str:
    """The stamp stored in ``d/fts.sqlite``; ``""`` when missing or unreadable."""
    f = d / FILE
    if not f.is_file():
        return ""
    try:
        with _connect(f) as con:
            row = con.execute("select value from meta where key='stamp'").fetchone()
    except sqlite3.Error:
        return ""
    return str(row[0]) if row else ""


def ensure(d: Path, chunks: Sequence[dict[str, Any]], tag: str) -> bool:
    """The FTS file matches ``tag``: built lazily from the stored chunks if not."""
    if not available():
        return False
    if current(d) == tag:
        return True
    return write(d, chunks, tag)


def match_query(words: Sequence[str]) -> str:
    """An FTS5 MATCH expression: any of ``words`` (each quoted, so ``+``,
    ``-``, ``.`` or ``:`` in a word are never read as query syntax)."""
    out = []
    for w in words:
        w = re.sub(r"[\"\x00]", "", w).strip()
        if w:
            out.append(f'"{w}"')
    return " OR ".join(dict.fromkeys(out))


def search(d: Path, words: Sequence[str], limit: int) -> list[int]:
    """Chunk positions best BM25 first; ``[]`` without FTS5, file or words."""
    expr = match_query(words)
    f = d / FILE
    if not expr or not available() or not f.is_file():
        return []
    try:
        with _connect(f) as con:
            rows = con.execute(
                "select rowid from chunks where chunks match ? "
                f"order by bm25(chunks, {HEADING_WEIGHT}, 1.0) limit ?",
                (expr, int(limit)),
            ).fetchall()
    except sqlite3.Error:
        return []
    return [int(r[0]) for r in rows]
