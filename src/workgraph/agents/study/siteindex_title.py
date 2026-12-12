# SPDX-License-Identifier: Apache-2.0
"""A page's real title when its ``<title>`` names only the platform (ADR-0077 §39).

A Medium post rendered in the study browser keeps the ``<title>`` "Medium";
some sites title every page with their brand ("Cerebras", "LLDcoding") or
leave it empty. Such a title says nothing about the page, and the first
heading is often the publication's name ("Netflix TechBlog"), not the
post's. ``better`` picks, in order: the page's ``og:title``/``twitter:title``,
the heading that shares most words with the URL's slug, the first ``<h1>``,
the first heading. A page with a real title keeps it.
"""

from __future__ import annotations

import html as _html
import re
import urllib.parse

# names of blog platforms that title a page with their own name
PLATFORMS = frozenset({"medium", "substack", "hashnode", "dev community", "blogger"})
_META = re.compile(
    r"<meta\b[^>]*?(?:property|name)\s*=\s*[\"'](?:og|twitter):title[\"'][^>]*>",
    re.I,
)
_CONTENT = re.compile(r"content\s*=\s*\"([^\"]*)\"|content\s*=\s*'([^']*)'", re.I)
_H1 = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.I | re.S)
_TAGS = re.compile(r"<[^>]+>")
_WORD = re.compile(r"[a-z0-9]+")
_POST_ID = re.compile(r"-[0-9a-f]{8,12}$")
_FILE = re.compile(r"\.(?!html?$)[a-z0-9]{1,5}$", re.I)  # feed, PDF, code ...
_HOME = re.compile(r"^(?:index\.html?)?$", re.I)
# words a slug shares with any title: they name nothing
_FILLER = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "by", "for", "from", "how", "in",
        "into", "is", "it", "of", "on", "or", "the", "to", "using", "vs",
        "what", "when", "why", "with", "without", "your",
    }
)  # fmt: skip


def _flat(s: str) -> str:
    return re.sub(r"[\W_]", "", s.casefold())


def _brand(url: str) -> str:
    """The site's name in its host: cerebras for www.cerebras.ai."""
    host = urllib.parse.urlsplit(url).netloc.lower().split(":")[0]
    parts = [p for p in host.split(".") if p and p != "www"]
    return parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")


def _platform(title: str) -> bool:
    """Empty or a blog platform's name: any heading says more."""
    t = " ".join((title or "").split())
    return not t or t.lower() in PLATFORMS


def _brand_only(url: str, title: str) -> bool:
    """The site's own name on a page below its home page."""
    last = urllib.parse.urlsplit(url).path.strip("/").rsplit("/", 1)[-1]
    if _HOME.match(last) and "/" not in urllib.parse.urlsplit(url).path.strip("/"):
        return False
    return bool(title.strip()) and _flat(title) == _flat(_brand(url))


def generic(url: str, title: str) -> bool:
    """Does ``title`` say nothing about the page (empty, the platform's or the
    site's own name on a page below the home page)?"""
    return _platform(title) or _brand_only(url, title)


def _slug_words(url: str) -> set[str]:
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    last = _POST_ID.sub("", path.rsplit("/", 1)[-1].lower())
    return {w for w in _WORD.findall(last) if w not in _FILLER}


def _by_slug(url: str, headings: list[str]) -> str:
    """The heading the URL's slug names: most shared words (filler words
    left out), at least two and half the slug's (one for a one-word slug)."""
    want = _slug_words(url)
    if not want:
        return ""
    best, got = "", 0
    for h in headings:
        n = len(want & set(_WORD.findall(h.lower())))
        if n > got:
            best, got = h, n
    return best if got >= max(min(2, len(want)), len(want) / 2) else ""


def _meta_title(raw: str) -> str:
    for m in _META.finditer(raw[:300_000]):
        c = _CONTENT.search(m.group(0))
        if c:
            t = " ".join(_html.unescape(c.group(1) or c.group(2) or "").split())
            if t:
                return t
    return ""


def _first_h1(raw: str) -> str:
    m = _H1.search(raw[:3_000_000])
    if not m:
        return ""
    return " ".join(_html.unescape(_TAGS.sub(" ", m.group(1))).split())


def better(url: str, title: str, headings: list[str], raw: str = "") -> str:
    """``title``, or a real one when it is generic (see module doc). ``raw``
    (the HTML) is optional: a stored page has only its headings."""
    if not generic(url, title):
        return title
    picks = [_meta_title(raw) if raw else "", _by_slug(url, headings)]
    page = not _FILE.search(urllib.parse.urlsplit(url).path)
    if _platform(title) and page:  # a brand title: only a sure pick
        # the first heading that is not the site's name ("Netflix TechBlog")
        picks += [_first_h1(raw) if raw else "", *headings[:3]]
    for pick in picks:
        if pick and not generic(url, pick):
            return pick
    return title
