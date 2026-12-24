# SPDX-License-Identifier: Apache-2.0
"""Text out of the files the notes index reads (ADR-0093 §2).

- HTML: ``trafilatura`` (main content, markdown headings) when that optional
  library is importable, else the built-in ``kb.html_to_text``.
- PDF: the ``docling`` CLI (layout-aware, markdown) when on PATH, else
  ``pdftotext -layout`` (poppler), else the file is skipped with a log line.
- EPUB: a zip of XHTML chapters, read with ``zipfile`` in spine order (the
  OPF manifest) and the built-in HTML-to-text; standard library only.

Every tool is optional; nothing here is a required dependency. Tools are
called through an injectable ``run`` so tests use fakes.
"""

from __future__ import annotations

import posixpath
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import report

PDF_EXT = {".pdf"}
EPUB_EXT = {".epub"}
HTML_EXT = {".html", ".htm"}
TOOL_TIMEOUT = 600
EPUB_MAX_BYTES = 40_000_000  # uncompressed text read from one book at most

Run = Callable[..., Any]  # subprocess.run-compatible
Log = Callable[[str], None]
HtmlText = Callable[[str], str]

_warned: set[str] = set()


def _quiet(msg: str) -> None:
    return None


def _once(log: Log, key: str, msg: str) -> None:
    """A missing tool is said once per process, not once per file."""
    if key not in _warned:
        _warned.add(key)
        log(msg)


def html(raw: str, fallback: HtmlText) -> str:
    """Main text of an HTML page (``trafilatura`` if installed, else ``fallback``)."""
    try:
        import trafilatura  # type: ignore[import-not-found]
    except ImportError:
        return fallback(raw)
    try:
        out = trafilatura.extract(
            raw,
            output_format="markdown",
            include_comments=False,
            include_tables=True,
        )
    except Exception:  # an odd page must not stop indexing
        report.exception("study", "html", expected=report.MODEL_ERRORS)
        out = None
    return str(out) if out else fallback(raw)


def pdf(
    path: Path,
    run: Run = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    log: Log = _quiet,
) -> str:
    """Text of a PDF; ``""`` when no tool can read it (logged)."""
    tool = which("docling")
    if tool:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                # docs: docling convert [OPTIONS] SOURCE; --to md, --output DIR
                run(
                    [tool, "convert", "--to", "md", "--output", tmp, str(path)],
                    capture_output=True,
                    text=True,
                    timeout=TOOL_TIMEOUT,
                    check=True,
                )
                outs = sorted(Path(tmp).rglob("*.md"))
                if outs:
                    text = outs[0].read_text(encoding="utf-8", errors="replace")
                    if text.strip():
                        return text
            except (OSError, subprocess.SubprocessError) as exc:
                log(f"docling could not read {path.name}: {exc}; trying pdftotext")
    tool = which("pdftotext")
    if tool:
        try:
            done = run(
                [tool, "-layout", "-enc", "UTF-8", str(path), "-"],
                capture_output=True,
                text=True,
                timeout=TOOL_TIMEOUT,
                check=True,
            )
            return str(done.stdout or "")
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"pdftotext could not read {path.name}: {exc}")
            return ""
    _once(
        log,
        "pdf",
        "PDF notes skipped: no PDF reader; install with: brew install poppler "
        "(or pipx install docling for layout-aware text)",
    )
    return ""


def can_read(suffix: str, which: Callable[[str], str | None] = shutil.which) -> bool:
    """Can this Mac read files of ``suffix``? (PDF needs docling or pdftotext,
    so PDFs are left out of the index, not stored empty, until one is there.)"""
    suffix = suffix.lower()
    if suffix in PDF_EXT:
        return bool(which("docling") or which("pdftotext"))
    return True


EPUB_META_MAX_BYTES = 2_000_000  # container.xml / OPF manifest


def _read_capped(z: zipfile.ZipFile, name: str, limit: int) -> bytes:
    """At most ``limit`` uncompressed bytes of one member. Reads through a stream
    so a crafted member (zip bomb) never inflates past the cap in memory."""
    if limit <= 0:
        return b""
    with z.open(name) as fh:
        return fh.read(limit)


def _spine(z: zipfile.ZipFile) -> list[str]:
    """Chapter files in reading order (OPF spine), else every XHTML by name."""
    names = z.namelist()
    try:
        root = ET.fromstring(
            _read_capped(z, "META-INF/container.xml", EPUB_META_MAX_BYTES)
        )
        rootfile = next(e for e in root.iter() if e.tag.endswith("rootfile"))
        opf_path = str(rootfile.get("full-path") or "")
        opf = ET.fromstring(_read_capped(z, opf_path, EPUB_META_MAX_BYTES))
        base = posixpath.dirname(opf_path)
        items = {
            str(e.get("id")): posixpath.normpath(
                posixpath.join(base, str(e.get("href")))
            )
            for e in opf.iter()
            if e.tag.endswith("item") and e.get("href")
        }
        order = [
            items[str(e.get("idref"))]
            for e in opf.iter()
            if e.tag.endswith("itemref") and str(e.get("idref")) in items
        ]
        found = [n for n in order if n in names]
        if found:
            return found
    except (KeyError, StopIteration, ET.ParseError):
        pass
    return sorted(n for n in names if re.search(r"\.x?html?$", n, re.I))


def epub(path: Path, html_text: HtmlText, log: Log = _quiet) -> str:
    """Text of an EPUB's chapters, in reading order; ``""`` if unreadable."""
    try:
        with zipfile.ZipFile(path) as z:
            parts, used = [], 0
            for name in _spine(z):
                left = EPUB_MAX_BYTES - used
                if left <= 0:
                    break
                data = _read_capped(z, name, left)
                used += len(data)
                parts.append(html_text(data.decode("utf-8", errors="replace")))
    except (OSError, zipfile.BadZipFile, KeyError) as exc:
        log(f"EPUB skipped {path.name}: {exc}")
        return ""
    return "\n\n".join(p.strip() for p in parts if p.strip())


def text(
    path: Path,
    html_fallback: HtmlText,
    run: Run = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    log: Log = _quiet,
) -> str:
    """Raw text of any indexed file type (before whitespace clean-up)."""
    suffix = path.suffix.lower()
    if suffix in PDF_EXT:
        return pdf(path, run, which, log)
    if suffix in EPUB_EXT:
        return epub(path, html_fallback, log)
    raw = path.read_text(encoding="utf-8", errors="replace")
    if suffix in HTML_EXT:
        return html(raw, html_fallback)
    return raw
