# SPDX-License-Identifier: Apache-2.0
"""Words of a goal and of a page, made comparable (ADR-0077 §39, goal crawl).

No model and no network: lower case, stop words out, a light stem
("caching" -> "cach", "shards" -> "shard"), so a goal topic and the words in
a title, a link or a URL slug meet even when their forms differ. A *phrase*
is the stems of one topic ("consistent hashing" -> ("consist", "hash")).
"""

from __future__ import annotations

import re
import urllib.parse

_WORD = re.compile(r"[a-z0-9][a-z0-9+#]*")
STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "our",
        "that",
        "the",
        "their",
        "this",
        "to",
        "vs",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "you",
        "your",
        "we",
        "using",
        "use",
        "about",
        "all",
        "more",
        "most",
        "best",
        "new",
        "top",
        "guide",
        "part",
        "intro",
        "introduction",
        "overview",
        "basics",
        "complete",
        "ultimate",
    ]
)
# Words that say nothing on their own: they count inside a phrase only.
GENERIC = frozenset(
    [
        "system",
        "systems",
        "design",
        "designing",
        "data",
        "learn",
        "learning",
        "course",
        "courses",
        "lesson",
        "tutorial",
        "tutorials",
        "article",
        "articles",
        "blog",
        "post",
        "posts",
        "page",
        "pages",
        "question",
        "questions",
        "interview",
        "interviews",
        "problem",
        "problems",
        "practice",
        "example",
        "examples",
        "pattern",
        "patterns",
        "concept",
        "concepts",
        "engineer",
        "engineering",
        "software",
        "code",
        "coding",
        "real",
        "world",
        "scale",
        "scaling",
        "work",
        "works",
        "working",
    ]
)
_SUFFIXES = ("ing", "ies", "es", "ed", "ly", "s")


def stem(word: str) -> str:
    w = word.lower()
    if len(w) <= 4 or not w.isalpha():
        return w
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            w = w[: -len(suf)]
            if suf == "ies":
                w += "y"
            break
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]  # "cache"/"caching" -> "cach", "shard"/"sharded" alike
    return w


GENERIC_STEMS = frozenset(stem(g) for g in GENERIC)


def words(text: str) -> list[str]:
    """Stems of ``text`` in order, stop words dropped."""
    return [stem(w) for w in _WORD.findall((text or "").lower()) if w not in STOP]


def slug_words(url: str) -> str:
    """The words in a URL's path ("/blog/consistent-hashing" -> "blog consistent
    hashing"); a sitemap URL has no link text, its slug stands in."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
    return " ".join(re.split(r"[/_\-.]+", re.sub(r"\.(html?|php|aspx?)$", "", path)))


def phrases(text: str) -> list[tuple[str, ...]]:
    """Topic phrases of a free-text goal or curriculum concept: split on
    commas, colons, "and", "vs", "or", parentheses; each part's stems."""
    out: list[tuple[str, ...]] = []
    parts = re.split(r"[,;:()/]|\band\b|\bvs\.?\b|\bor\b|\bversus\b", text.lower())
    for part in parts:
        p = tuple(dict.fromkeys(words(part)))
        if not p or (len(p) == 1 and p[0] in GENERIC_STEMS):
            continue
        if p not in out:
            out.append(p[:4])
    return out


def match(phrase: tuple[str, ...], bag: set[str]) -> float:
    """How much of ``phrase`` is in ``bag`` (a set of stems): 1.0 all,
    a part when at least two thirds of a 3+ word phrase are, else 0."""
    if not phrase:
        return 0.0
    hit = sum(1 for w in phrase if w in bag)
    if hit == len(phrase):
        return 1.0
    if len(phrase) >= 3 and hit / len(phrase) >= 0.66:
        return 0.6
    return 0.0
