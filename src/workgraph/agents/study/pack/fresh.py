# SPDX-License-Identifier: Apache-2.0
"""The newest concepts, dated by the laptop clock (ADR-0077 §12-13).

Local models know nothing after their training cutoff, so "latest" comes from
the outside: official engineering and research blogs, expert blogs, research
papers, Hacker News and Medium tags (``sources.py``). On a priority role's day:

1. *Collect* the items of the last ``days`` days from every usable source on
   the role's topics (parallel, self-healing; ``sources.collect``).
2. *Rank* them: tier trust x learned source quality x recency, plus a bonus
   for each other source with a similar title (several independent sources on
   one topic is the strongest signal that it matters, and that it is real).
3. *Choose*: the writer names ONE engineering concept from the top items and
   the items it comes from.
4. *Corroboration gate*: the concept needs an official, papers or expert
   source, or two different sources. A Medium post or a link list alone is
   never enough; the writer gets one more try, then the curriculum is used.
5. *Ground*: the full text of the chosen articles (``article.py``) goes with
   the pack as ``sources``; the writer, every reviewer and the judge see it,
   so a fact newer than a model is not "corrected" away, and a claim in
   neither the sources nor the model's certain knowledge is marked unverified.

Nothing about the developer is sent anywhere: only public feeds are read.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Callable
from typing import Any

from workgraph.agents.hub.curriculum import Role
from workgraph.agents.study.feeds import Fetch, Item, fetch

TOP = 30  # items shown to the writer
PER_SOURCE = 3  # at most this many per source in that list (diversity)
KEEP = 3  # items kept as grounding sources
STRONG_TIERS = {"official", "papers", "expert"}
SIMILAR = 0.34  # word-overlap (Jaccard) for "another source covers this"
_STOP = set(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "how",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "using",
        "via",
        "we",
        "what",
        "why",
        "with",
        "your",
        "new",
        "our",
        "you",
    ]
)

Chat = Callable[[str, str, str, int], str]
Log = Callable[[str], None]

PICK = """Today is {today} (this computer's clock). Below are the most relevant
engineering and AI items
published in the last {days} days (most of this is newer than your training
data). Each line: id, [tier source, date, how many other sources cover it].
{items}

Concepts already studied (do not repeat them):
{past}

Pick ONE ENGINEERING concept from these items that a {title} candidate could be
asked about in interviews now: how to build, serve, evaluate, secure, scale or
operate real systems (for AI: agents and tool use, retrieval and memory,
inference and serving, evaluation, guardrails, fine-tuning; for backend:
architecture, data, reliability, performance). Skip product announcements
without engineering content, pure theory, benchmark results and domain science.
Prefer items from official, papers or expert sources and items several sources
cover. Name it the way an engineer would, under 12 words, and list the ids of
the 1 to 3 items it comes from. If none fits, reply with an empty concept.
{retry}Reply with one JSON object and nothing else:
{{"concept": "...", "items": [1, 2]}}
"""

RETRY = """Your last pick was backed only by community posts or link lists. Pick a
concept backed by an official, papers or expert item, or by two different
sources.
"""

SOURCES = """
Recent sources, dated (newer than your training data may be). Treat them as the
ground truth for anything new; cite them as [S1], [S2]; if a detail is in
neither the sources nor your certain knowledge, say it is unverified rather
than guessing:
{sources}
"""


def words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if w not in _STOP}


def _similar(a: set[str], b: set[str]) -> bool:
    return bool(a and b) and len(a & b) / len(a | b) >= SIMILAR


def rank(
    items: list[Item], today: dt.date, days: int, quality: dict[str, float]
) -> list[tuple[Item, float, int]]:
    """(item, score, other sources on the same topic), best first."""
    from workgraph.agents.study.pack.sources import TRUST

    bags = [words(i.title) for i in items]
    out = []
    seen_urls: set[str] = set()
    for n, item in enumerate(items):
        if item.url in seen_urls:
            continue
        seen_urls.add(item.url)
        others = {
            items[m].source
            for m in range(len(items))
            if m != n and items[m].source != item.source and _similar(bags[n], bags[m])
        }
        age = max(0, (today - item.date).days)
        recency = 1.0 - 0.5 * min(1.0, age / max(1, days))
        try:
            upvotes = max(0, int(item.extra.get("upvotes", 0)))
        except (TypeError, ValueError):
            upvotes = 0
        votes = math.log1p(upvotes) / 25
        score = (
            TRUST.get(item.tier, 0.5) * quality.get(item.source, 1.0) * recency
            + 0.25 * len(others)
            + votes
        )
        out.append((item, round(score, 4), len(others)))
    return sorted(out, key=lambda t: -t[1])


def shortlist(
    ranked: list[tuple[Item, float, int]], n: int = TOP
) -> list[tuple[Item, float, int]]:
    """Best ``n`` with at most ``PER_SOURCE`` per source, so one busy feed
    (hundreds of papers a week) cannot crowd out the engineering blogs."""
    per: dict[str, int] = {}
    out = []
    for row in ranked:
        src = row[0].source
        if per.get(src, 0) >= PER_SOURCE:
            continue
        per[src] = per.get(src, 0) + 1
        out.append(row)
        if len(out) == n:
            break
    return out


def corroborated(used: list[Item]) -> bool:
    return (
        any(i.tier in STRONG_TIERS for i in used) or len({i.source for i in used}) >= 2
    )


def choose(
    chat: Chat,
    writer: str,
    role: Role,
    ranked: list[tuple[Item, float, int]],
    past: list[str],
    today: dt.date,
    days: int,
    log: Log = lambda m: None,
) -> tuple[str, list[Item]]:
    """(concept, its items); ("", []) when nothing fits or nothing is backed."""
    top = shortlist(ranked)
    if not top:
        return "", []
    lines = "\n".join(
        f"{n}. [{i.tier} {i.source}, {i.date.isoformat()}, +{k}] {i.title}: "
        f"{(i.summary or i.content)[:240]}"
        for n, (i, _, k) in enumerate(top, 1)
    )
    from workgraph.agents.study.pack.generate import parse_json

    retry = ""
    for _ in range(2):
        user = PICK.format(
            today=today.isoformat(),
            days=days,
            items=lines,
            past="\n".join(f"- {c}" for c in past[-60:]) or "- (none)",
            title=role.title,
            retry=retry,
        )
        try:
            data = parse_json(chat(writer, "You pick interview topics.", user, 300))
        except ValueError:
            return "", []
        concept = " ".join(str(data.get("concept") or "").split()).strip('"')
        ids: list[int] = []
        picked = data.get("items") or data.get("papers") or []
        for x in picked if isinstance(picked, list) else [picked]:
            try:
                ids.append(int(str(x)))
            except (TypeError, ValueError):
                continue
        used = [top[i - 1][0] for i in dict.fromkeys(ids) if 1 <= i <= len(top)][:KEEP]
        if not concept or not used:
            return "", []
        if corroborated(used):
            return concept, used
        log(f"fresh: '{concept}' is backed only by {used[0].source}; asking again")
        retry = RETRY
    return "", []


def ground(used: list[Item], get: Fetch = fetch) -> list[dict[str, Any]]:
    """Pack ``sources``: each item with the full text of its article."""
    from workgraph.agents.study.pack.article import full_text

    return [
        {
            "title": i.title,
            "date": i.date.isoformat(),
            "url": i.url,
            "source": i.source,
            "tier": i.tier,
            "abstract": full_text(i, get),
        }
        for i in used
    ]


def _where(s: dict[str, Any]) -> str:
    return ", ".join(str(x) for x in (s.get("source"), s["date"], s["url"]) if x)


def sources_block(sources: list[dict[str, Any]], limit: int = 9000) -> str:
    """Prompt text for the pack's dated sources ("" when there are none)."""
    if not sources:
        return ""
    each = max(800, limit // len(sources))
    parts = [
        f"[S{n}] {s['title']} ({_where(s)})\n{str(s.get('abstract', ''))[:each]}"
        for n, s in enumerate(sources, 1)
    ]
    return SOURCES.format(sources="\n\n".join(parts))
