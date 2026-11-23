# SPDX-License-Identifier: Apache-2.0
"""Main text of an article page, for grounding a fresh concept (§13).

A feed often carries only a teaser, and a title alone lets a model invent the
rest. The chosen articles are fetched once and reduced to their readable text:
paragraphs, list items, headings and code inside ``<article>``/``<main>``
(the whole body when a page has neither), without navigation, scripts or
footers. Capped at ``MAX_CHARS``.
"""

from __future__ import annotations

import http.client
import zlib
from html.parser import HTMLParser

from workgraph.agents.study.feeds import Fetch, Item, fetch

MAX_CHARS = 6000
MIN_FEED_TEXT = 1500  # feed content this long is the article already
_KEEP = {"p", "li", "h1", "h2", "h3", "h4", "pre", "blockquote", "td"}
_SKIP = {"script", "style", "nav", "header", "footer", "aside", "form", "noscript"}
_ROOT = {"article", "main"}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.keep = 0
        self.in_root = 0
        self.root_blocks: list[str] = []
        self.blocks: list[str] = []
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self.skip += 1
        elif tag in _ROOT:
            self.in_root += 1
        elif tag in _KEEP:
            self.flush()  # "<p>a<p>b": the end tag is optional in HTML
            self.keep += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP and self.skip:
            self.skip -= 1
        elif tag in _ROOT and self.in_root:
            self.flush()
            self.in_root -= 1
        elif tag in _KEEP:
            self.flush()
            if self.keep:
                self.keep -= 1

    def flush(self) -> None:
        text = " ".join("".join(self._buf).split())
        self._buf = []
        if len(text) > 30:
            (self.root_blocks if self.in_root else self.blocks).append(text)

    def handle_data(self, data: str) -> None:
        if self.keep and not self.skip:
            self._buf.append(data)


def main_text(page: str) -> str:
    parser = _Text()
    parser.feed(page)
    parser.close()
    parser.flush()
    blocks = parser.root_blocks or parser.blocks
    return "\n".join(blocks)[:MAX_CHARS]


def full_text(item: Item, get: Fetch = fetch) -> str:
    """The article's text: the feed's own content when long enough, else the page."""
    if len(item.content) >= MIN_FEED_TEXT:
        return item.content[:MAX_CHARS]
    try:
        page = get(item.url).decode("utf-8", "replace")
    except (OSError, ValueError, EOFError, zlib.error, http.client.HTTPException):
        # a truncated or corrupt gzip body, an IncompleteRead: use the teaser
        return (item.content or item.summary)[:MAX_CHARS]
    text = main_text(page)
    return text if len(text) > len(item.content) else item.content[:MAX_CHARS]
