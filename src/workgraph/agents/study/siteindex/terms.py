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
from collections.abc import Set as AbstractSet
from functools import lru_cache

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


@lru_cache(maxsize=1 << 17)
def stem(word: str) -> str:
    w = word.lower()
    if len(w) <= 4 or not w.isalpha():
        return w
    if w.endswith(("ancer", "encer")):
        return w[:-2]  # "balancer" -> "balanc", like "balancing" and "balance"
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


# Words sites write closed that topics write open. Seen 2026-11-30: the only
# public pages on "fan-out on write" were /learn/.../fanout and
# .../hybrid-fanout, never matched, so the gap stayed open.
COMPOUND = {
    "fanout": ("fan", "out"),
    "fanin": ("fan", "in"),
    "hotkey": ("hot", "key"),
    "hotkeys": ("hot", "keys"),
    "loadbalancer": ("load", "balancer"),
    "loadbalancing": ("load", "balancing"),
    "ratelimit": ("rate", "limit"),
    "ratelimiter": ("rate", "limiter"),
    "ratelimiting": ("rate", "limiting"),
    # plurals too short for ``stem``: "LLMs" never matched "LLM" (2026-12-28)
    "llms": ("llm",),
    "apis": ("api",),
    "gpus": ("gpu",),
    "cpus": ("cpu",),
    "slas": ("sla",),
}


def words(text: str) -> list[str]:
    """Stems of ``text`` in order, stop words dropped; a closed compound
    (``COMPOUND``: "fanout") gives the words of its open form."""
    out = []
    for w in _WORD.findall((text or "").lower()):
        for part in COMPOUND.get(w, (w,)):
            if part not in STOP:
                out.append(stem(part))
    return out


def bag(text: str) -> frozenset[str]:
    """The set of ``words``, kept for the next goal: a page is scored for every
    goal in turn, and splitting its text again each time was 78% of a rescore
    (measured 2026-12-27)."""
    return _short_bag(text) if len(text) <= SHORT else _long_bag(text)


SHORT = 400  # titles, link texts and addresses; longer is a page's text


@lru_cache(maxsize=1 << 14)
def _short_bag(text: str) -> frozenset[str]:
    return frozenset(words(text))


@lru_cache(maxsize=8)
def _long_bag(text: str) -> frozenset[str]:
    return frozenset(words(text))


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


def match(phrase: tuple[str, ...], bag: AbstractSet[str]) -> float:
    """How much of ``phrase`` is in ``bag`` (a set of stems): 1.0 all,
    a part when at least two thirds of a 3+ word phrase are, else 0."""
    if not phrase:
        return 0.0
    hit = 0
    for w in phrase:  # a plain loop: called 17 goals x 24 topics per link
        if w in bag:
            hit += 1
    if hit == len(phrase):
        return 1.0
    if len(phrase) >= 3 and hit / len(phrase) >= 0.66:
        return 0.6
    return 0.0
