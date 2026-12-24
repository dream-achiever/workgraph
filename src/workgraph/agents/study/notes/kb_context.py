# SPDX-License-Identifier: Apache-2.0
"""Contextual retrieval: each chunk is embedded with a line about its document.

A chunk cut from the middle of a long page ("## Trade-offs", three
paragraphs) has lost what it belongs to: search for "consistent hashing
trade-offs" cannot tell it from the trade-offs of any other page. Before a
file's chunks are embedded, one line about the whole document is put in front
of each (Anthropic's "contextual retrieval"): the local writer model's
one-sentence summary when ``kb.build`` gets a ``context`` function (one call
per file, cached in ``index.json`` until the file changes), otherwise the
document's own title. The chunk text shown to you and to the writer stays the
chunk; only the embedded input carries the line.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from workgraph import report

Context = Callable[[str, str], str]  # (file path, file text) -> one line
Chat = Callable[[str, str, str, int], str]

MAX_CHARS = 200  # one line in front of every chunk of the file
SOURCE_CHARS = 4000  # the start of the document the model reads
_H1 = re.compile(r"^\s*#\s+(.+?)\s*#*\s*$", re.M)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)

SYSTEM = "You describe documents in one plain sentence. No preamble."
ASK = """In ONE sentence of at most 30 words, say what this document is and
which topic it teaches, so a reader of any single section knows where it
comes from. Name the topic exactly; no numbers, no opinions.

Document {name}:
{text}
"""


def title_of(path: str, text: str) -> str:
    """The document's own title: its first ``# heading``, an HTML ``<title>``,
    or the file name in words."""
    m = _H1.search(text[:20000]) or _TITLE.search(text[:20000])
    if m:
        return _one_line(re.sub(r"<[^>]+>", "", m.group(1)))
    stem = Path(path).stem
    return _one_line(re.sub(r"[-_.]+", " ", stem))


def _one_line(text: str) -> str:
    return " ".join(str(text).split())[:MAX_CHARS]


def summarizer(chat: Chat, model: str, log: Callable[[str], None]) -> Context:
    """A ``kb.Context`` that asks ``model`` for one sentence per document,
    and falls back to the title when the model fails or answers nothing."""

    def context(path: str, text: str) -> str:
        title = title_of(path, text)
        try:
            line = chat(
                model,
                SYSTEM,
                ASK.format(name=title, text=text[:SOURCE_CHARS]),
                80,
            )
        except Exception as exc:  # the title is still a useful context
            report.exception("study", "context", exc, expected=report.MODEL_ERRORS)
            log(f"  context for {Path(path).name}: title only ({type(exc).__name__})")
            return title
        line = _one_line(
            re.sub(r"^(this document|summary)\s*[:\-]\s*", "", line or "", flags=re.I)
        )
        return line if len(line.split()) >= 4 else title

    return context


def embed_input(context: str, heading: str, text: str, limit: int = 2000) -> str:
    """What is embedded for one chunk: the document line, heading, text."""
    head = f"{context}\n" if context else ""
    return f"{head}{heading}\n{text}"[:limit]
