# SPDX-License-Identifier: Apache-2.0
"""A course chapter is the day's concept only when it serves your goal
(ADR-0077 §39.14).

``runner.course_pick`` makes the chapter you are on in a course you take the
concept of every other study day, before the goal-steered pick runs. It never
looked at your goal: a beginner chapter of a language course you opened once
("Go programming: Hello World, Packages, and Modules") became half of your
study days, written as interview questions for a senior backend role.

Here a chapter fits when its course name or title names a goal topic, or its
text is about your goal: at least ``MIN_PER_1K`` goal-topic mentions per
1,000 words across at least ``MIN_TOPICS`` different topics. Measured on two
real chapters: a Go "Hello World" chapter 2.7 per 1,000 words (passing
mentions of http, cache, compiler), a Generative AI chapter 13.5 (LLM,
transformer, embedding, RAG, cache). A chapter that does not fit is skipped
and the day falls through to the goal-steered pick.

Two kinds of chapter do not fit: a beginner chapter (hello world,
installing, setup, "introduction to", basics, syntax), below a senior
interview, unless its title names one of your goal topics; and, always, a
broad survey
("... Deep Dive", overview, crash course) whose text spreads over
``BROAD_TOPICS`` or more goal topics with none above ``BROAD_TOP_SHARE`` of
the mentions: one day cannot teach five topics so that they stay learned.

Local and read-only. Without goals (or without the site index) every chapter
fits, exactly as before.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_terms as terms

MIN_PER_1K = 6.0
MIN_TOPICS = 2
BROAD_TOPICS = 5  # a survey chapter touches this many goal topics or more
BROAD_TOP_SHARE = 0.5  # ...and no single one has half of the mentions (focused)
_BEGINNER = re.compile(
    r"\bhello[\s,-]*world\b|getting started|\binstall(ing|ation)?\b|\bsetup\b"
    r"|\bintro(duction)? to\b|\bbasics\b|first (program|steps)|\bsyntax\b"
    r"|\bvariables\b",
    re.I,
)
_BROAD = re.compile(
    r"deep[\s-]*dive|\boverview\b|crash course|everything about|"
    r"\bfundamentals\b|\blandscape\b",
    re.I,
)

Fit = Callable[[str, str], str]  # (title, text) -> "" when it fits, else why not


def _grams(words: list[str], sizes: Iterable[int]) -> Counter[tuple[str, ...]]:
    out: Counter[tuple[str, ...]] = Counter()
    for k in sizes:
        for i in range(len(words) - k + 1):
            out[tuple(words[i : i + k])] += 1
    return out


def check(topics: list[tuple[str, ...]], title: str, text: str) -> str:
    """Empty when the chapter fits the goal topics, else a short reason."""
    topics = [t for t in topics if t]
    if not topics:
        return ""
    head = set(terms.words(title))
    named = [" ".join(t) for t in topics if terms.match(t, head) >= 1.0]
    if _BEGINNER.search(title) and not named:  # unless your goal names it
        return "a beginner chapter: below a senior interview"
    words = terms.words(text)
    grams = _grams(words, {len(t) for t in topics})
    hits = {t: grams[t] for t in topics if grams[t]}
    total = sum(hits.values())
    if (
        _BROAD.search(title)
        and len(hits) >= BROAD_TOPICS
        and max(hits.values()) / total < BROAD_TOP_SHARE
    ):
        return (
            f"a broad survey: {len(hits)} goal topics, none above "
            f"{BROAD_TOP_SHARE:.0%} of the mentions"
        )
    if named:
        return ""
    if not words:
        return "no goal topic in its title and no text"
    per_1k = 1000 * total / len(words)
    if per_1k >= MIN_PER_1K and len(hits) >= MIN_TOPICS:
        return ""
    return (
        f"off your goal: {per_1k:.1f} goal-topic mentions per 1,000 words "
        f"across {len(hits)} topic(s) (needs {MIN_PER_1K:g} across {MIN_TOPICS})"
    )


def topics_of(goals: Iterable[Any]) -> list[tuple[str, ...]]:
    seen: dict[tuple[str, ...], None] = {}
    for g in goals:
        for t in getattr(g, "topics", None) or []:
            stems = tuple(t.get("stems") or ())
            if stems:
                seen.setdefault(stems, None)
    return list(seen)


def for_run(paths: HubPaths, cfg: Any) -> Fit | None:
    """The goal check for today's course chapter; None without goals."""
    if not getattr(cfg, "site_index", False):
        return None
    from workgraph.agents.study import siteindex_frontier as frontier

    topics = topics_of(frontier.for_run(paths, cfg))
    if not topics:
        return None
    return lambda title, text: check(topics, title, text)
