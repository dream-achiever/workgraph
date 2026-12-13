# SPDX-License-Identifier: Apache-2.0
"""Questions asked on your indexed pages, as the daily pack's questions.

An interview-experience post, a Q&A page or an article that asks "How would
you shard a counter that takes a million writes a second?" is a real
question about the concept. ``asked`` collects those sentences from the
pages behind the pack (never Wikipedia or arXiv search hits); the outline is
told to use them, and ``attach`` links each pack question to the page that
asked it (no model: shared words), so the MD and the PDF can say where it
was asked. Nothing here blocks a pack: no page question, no change.
"""

from __future__ import annotations

import re
from typing import Any

from workgraph.agents.study import kb

ASKED_K = 8  # page questions offered to the outline
MIN_CHARS = 25  # shorter is a heading or a fragment ("Why?")
MAX_CHARS = 220  # longer is a paragraph that ends in a question mark
MATCH = 0.5  # share of a page question's words a pack question must keep
_SEARCHED = ("wikipedia.org/", "arxiv.org/")
# sentences end at ".", "!", "?" or a line break: "... cache. How do you
# evict?" gives "How do you evict?"
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_LEAD = re.compile(r"^(?:[-*•#>\d.)\s]+|q\d*[:.)]\s*|question\s*\d*[:.)]\s*)+", re.I)
# how a question starts: blog prose that ends in "?" ("Before we dive in,
# since we talk about memory, ...?") does not (live index, 2026-12-13)
_ASKS = re.compile(
    r"^(?:what|why|how|when|which|who|where|can|could|should|would|will|is|are|"
    r"do|does|did|design|explain|describe|walk|compare|given|suppose|imagine|"
    r"if|in what|tell)\b",
    re.I,
)
# asked of the reader of a blog, not in an interview
_RHETORICAL = re.compile(
    r"^(?:so |but |and |or )?(?:what if|why not|guess what|sounds? |right\b|"
    r"ready|want to|interested|did you know|have you ever|any questions|"
    r"what's next|what next|who am i)",
    re.I,
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", _LEAD.sub("", text.strip())).strip()


def asked(docs: list[Any], concept: str, k: int = ASKED_K) -> list[dict[str, str]]:
    """Up to ``k`` questions from ``docs`` (``refs.Doc``) that name a core
    word of ``concept``, each once, in page order: ``{"q", "url", "title"}``.
    Search hits (Wikipedia, arXiv) are skipped: they are not your pages."""
    from workgraph.agents.study import siteindex_ground as ground

    core = ground.core_words(concept)
    if not core:
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for d in docs:
        if any(s in d.url for s in _SEARCHED):
            continue
        for part in _SENTENCE.split(d.text):
            if not part.rstrip().endswith("?"):
                continue
            q = _clean(part)
            low = q.lower()
            if not MIN_CHARS <= len(q) <= MAX_CHARS or _RHETORICAL.match(low):
                continue
            if not _ASKS.match(low):
                continue
            if not any(ground.has_word(w, low) for w in core):
                continue
            key = " ".join(sorted(kb.terms(q)))
            if not key or key in seen:
                continue
            seen.add(key)
            out.append({"q": q, "url": d.url, "title": d.title or d.url})
            if len(out) >= k:
                return out
    return out


BLOCK = (
    "\nQuestions engineers were asked about this on pages you indexed "
    "(interview experiences, Q&A, articles). Use them as the pack's questions "
    "where they fit, reworded for a senior interview and kept close enough "
    "that the page still asks the same thing; write your own only for the "
    "places they leave empty:\n{items}\n"
)


def block(items: list[dict[str, str]]) -> str:
    """The outline prompt's list of page questions; "" without any."""
    if not items:
        return ""
    return BLOCK.format(items="\n".join(f"- {x['q']}" for x in items))


def _overlap(page_q: str, pack_q: str) -> float:
    a, b = set(kb.terms(page_q)), set(kb.terms(pack_q))
    return len(a & b) / len(a) if a else 0.0


def attach(questions: list[dict[str, Any]], items: list[dict[str, str]]) -> int:
    """Link each pack question to the page question it keeps the most words
    of (at least ``MATCH``), each page question used once: ``q["asked"] =
    {"q", "url", "title"}``. Returns how many were linked."""
    free = list(items)
    n = 0
    for q in questions:
        if not free or q.get("asked"):
            continue
        text = str(q.get("q") or "")
        best = max(free, key=lambda x: _overlap(x["q"], text))
        if _overlap(best["q"], text) >= MATCH:
            q["asked"] = dict(best)
            free.remove(best)
            n += 1
    return n


def where_md(q: dict[str, Any]) -> str:
    """One Markdown line naming the page that asked ``q``; "" when none."""
    a = q.get("asked")
    if not isinstance(a, dict) or not str(a.get("url") or "").startswith("https://"):
        return ""
    return f"*Asked on: [{a.get('title') or a['url']}]({a['url']})*"
