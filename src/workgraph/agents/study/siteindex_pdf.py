# SPDX-License-Identifier: Apache-2.0
"""PDF papers in the website index read as their text (ADR-0077 §39).

The crawl decoded every answer as an HTML page, so a bookmarked paper (the
Chord paper, Paxos Made Simple, USENIX papers) was stored as the PDF file's
raw bytes: ``%PDF-1.2 ... stream x��`` (56 to 2,885 characters of noise), and
search, coverage and the daily pack never saw a word of it (2026-12-13).

``is_pdf`` spots a PDF by its first bytes (the URL may not end in ``.pdf``);
``read`` turns it into a page with ``pdftotext`` (poppler, free) in reading
order: without ``-layout``, which puts a two-column paper's columns side by
side on one line. No tool, or a scanned PDF without text, raises ``short``
(the crawl's normal "read again later"), never stores noise. ``requeue_raw``
reads the papers stored as raw bytes before once more.
"""

from __future__ import annotations

import html
import re
import shutil
import sqlite3
import subprocess
import tempfile
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.study.siteindex_extract import Extract, extract
from workgraph.agents.study.siteindex_refresh import VIA as REREAD

Run = Callable[..., Any]

MAGIC = b"%PDF-"
TIMEOUT_S = 120
MIN_TEXT = 200  # fewer characters: a scanned PDF or an empty one
RAW_META = "pdf_raw_reread"  # day the papers stored as raw bytes were queued
_TITLE_MAX = 160


def is_pdf(data: bytes) -> bool:
    """A PDF file, whatever its URL ends in (a few bytes of space may lead)."""
    return data[:1024].lstrip()[:5] == MAGIC


def text_of(
    data: bytes,
    run: Run = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> str:
    """The PDF's text in reading order; '' when no tool can read it."""
    tool = which("pdftotext")
    if not tool:
        return ""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "paper.pdf"
        path.write_bytes(data)
        try:
            done = run(
                [tool, "-enc", "UTF-8", "-nopgbrk", str(path), "-"],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=True,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
    return str(done.stdout or "")


def _title(url: str, text: str) -> str:
    """The first real line (a paper's title), else the file name."""
    for line in text.splitlines():
        line = " ".join(line.split())
        if len(line) >= 8 and re.search(r"[A-Za-z]{3}", line):
            return line[:_TITLE_MAX]
    name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    return name.removesuffix(".pdf") or url


def read(
    url: str,
    data: bytes,
    run: Run = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> Extract:
    """``data`` (a PDF) as an index page; ``ReadError('short')`` when it has
    no readable text (no pdftotext, a scanned paper)."""
    from workgraph.agents.study.bookmarks_readers import ReadError

    text = text_of(data, run, which)
    if len(text.strip()) < MIN_TEXT:
        why = (
            "no text in the PDF"
            if which("pdftotext")
            else ("no PDF reader: brew install poppler")
        )
        raise ReadError("short", why)
    title = _title(url, text)
    paras = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text)]
    body = "".join(f"<p>{html.escape(p)}</p>" for p in paras if p)
    page = (
        f"<html><head><title>{html.escape(title)}</title></head><body><article>"
        f"<h1>{html.escape(title)}</h1>{body}</article></body></html>"
    )
    ex = extract(url, page)
    ex.title = title
    return ex


def stored_raw(text: str | None) -> bool:
    """A page stored as a PDF's raw bytes (before this reader)."""
    return (text or "").lstrip()[:5] == MAGIC.decode()


def requeue_raw(con: sqlite3.Connection, day: str) -> int:
    """Once per index: pages stored as a PDF's raw bytes are read again (as a
    re-read, so the 30-day freshness does not skip them). Returns pages
    queued."""
    from workgraph.agents.study import siteindex_store as store

    if store.get_meta(con, RAW_META):
        return 0
    rows = con.execute(
        "SELECT url, depth FROM pages "
        "WHERE status='ok' AND ltrim(text) LIKE '\\%PDF-%' ESCAPE '\\'"
    ).fetchall()
    for url, depth in rows:
        store.enqueue(con, url, int(depth or 0), 2.5, REREAD)
    store.set_meta(con, RAW_META, day)
    return len(rows)
