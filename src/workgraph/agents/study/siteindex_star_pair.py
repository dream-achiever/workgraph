# SPDX-License-Identifier: Apache-2.0
"""Pair your own incident stories with public postmortems (§39.8).

"Tell me about a production incident" goes better when your story sits next
to known failures of the same kind: the interviewer hears that you know the
pattern (a hot key, a retry storm, a cache stampede), not only your one
night. Your stories come from ``workgraph agents career stories`` (sanitised
RCA notes); public postmortems from the website indexes
(``siteindex_star.incidents``).

Both are read for **failure patterns** (``PATTERNS``: fixed phrases, no
model, so the same text always gives the same pairs). Each story gets the
public incidents that share the most patterns, complete STAR outlines
first. A story with no public match names its patterns, so you know which
postmortems to look for. Nothing leaves the laptop; story text is never
written into cards (they may be shown on the lock screen).
"""

from __future__ import annotations

import re
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

PER_STORY = 2  # public incidents shown per story

# failure pattern -> phrases (regular expressions, any one matches)
PATTERNS: dict[str, tuple[str, ...]] = {
    "hot key or partition": (
        r"hot (?:key|partition|shard|spot)s?", r"skewed (?:key|partition)",
        r"celebrity",
    ),
    "retry storm": (
        r"retry storm", r"retries amplif", r"retry (?:loop|amplification)",
        r"exponential backoff",
    ),
    "cache stampede": (
        r"thundering herd", r"cache stampede", r"cold cache",
        r"cache (?:miss|eviction)",
    ),
    "connection exhaustion": (
        r"connection pool", r"too many connections", r"pool exhaust",
        r"connection limit", r"max_connections", r"connections? (?:leak|timeout)",
    ),
    "cascading failure": (r"cascad\w*",),
    "bad deploy or config": (
        r"roll(?:ed)? ?back", r"revert(?:ed)?", r"bad deploy",
        r"config(?:uration)? (?:change|push|error)", r"feature flag",
    ),
    "dns": (r"\bdns\b",),
    "certificate or key": (
        r"certificate", r"\btls\b", r"\bssl\b", r"private key", r"key disclosure",
    ),
    "slow query or locks": (
        r"slow quer\w*", r"missing index", r"full table scan", r"query plan",
        r"lock contention", r"deadlock", r"database performance",
    ),
    "data or schema mismatch": (
        r"schema (?:mismatch|change|migration)", r"missing (?:column|table|field)",
        r"wrong (?:table|column|field)", r"data (?:corruption|inconsisten\w*)",
        r"omitted",
    ),
    "silent wrong result": (
        r"under-?estimat\w*", r"over-?estimat\w*", r"wrong (?:count|result|number)s?",
        r"miscount\w*", r"skewed", r"silently",
    ),
    "memory or disk": (
        r"out of memory", r"\boom\b", r"memory leak", r"disk (?:full|space)",
    ),
    "queue backlog": (
        r"backlog", r"consumer lag", r"queue (?:depth|backed up)", r"\blag\b",
    ),
    "overload": (
        r"overload\w*", r"load shedding", r"rate limit\w*", r"throttl\w*",
        r"capacity",
    ),
    "race condition": (
        r"race condition", r"concurrency bug", r"double (?:write|charge|send)",
    ),
    "dependency outage": (
        r"(?:third[- ]party|upstream|downstream|provider|vendor) "
        r"(?:outage|failure|down)",
        r"cloud provider",
    ),
    "privacy or consent": (
        r"\bgdpr\b", r"consent", r"personal data", r"\bpii\b", r"privacy",
    ),
}  # fmt: skip
_RX = {k: re.compile("|".join(v), re.I) for k, v in PATTERNS.items()}


def patterns(text: str) -> set[str]:
    return {k for k, rx in _RX.items() if rx.search(text or "")}


def _story_text(s: dict[str, Any]) -> str:
    stories = feature_hooks.load("career.stories")

    return " ".join(str(s.get(f) or "") for f in stories.FIELDS)


def _incident_text(inc: dict[str, Any]) -> str:
    parts = [str(inc.get("title") or "")]
    for v in (inc.get("outline") or {}).values():
        parts += [str(x) for x in v]
    return " ".join(parts)


def pair(
    mine: list[dict[str, Any]], public: list[dict[str, Any]], n: int = PER_STORY
) -> list[dict[str, Any]]:
    """Per story: its patterns and the ``n`` public incidents sharing most."""
    pub = [(inc, patterns(_incident_text(inc))) for inc in public]
    out = []
    for s in mine:
        own = patterns(_story_text(s))
        hits = sorted(
            (
                {"title": inc["title"], "url": inc["url"], "shared": sorted(own & p),
                 "complete": bool(inc.get("complete"))}
                for inc, p in pub
                if own & p
            ),
            key=lambda h: (-len(h["shared"]), not h["complete"], h["url"]),
        )  # fmt: skip
        out.append(
            {
                "id": str(s.get("id") or ""),
                "title": str(s.get("title") or "(untitled story)"),
                "patterns": sorted(own),
                "pairs": hits[:n],
            }
        )
    return out


def for_paths(paths: HubPaths) -> list[dict[str, Any]]:
    """Your stories (not dropped) paired with the indexed postmortems."""
    stories = feature_hooks.load("career.stories")
    from workgraph.agents.study import siteindex_star as star

    mine = [s for s in stories.load(paths)["stories"] if s.get("status") != "dropped"]
    return pair(mine, star.incidents(paths)) if mine else []


def lines(found: list[dict[str, Any]], pack_on: bool = False) -> list[str]:
    """Text for ``study site incidents --pair``; ``pack_on``: the eng-blogs
    seed pack (postmortem collections) is already in use."""
    if not found:
        return [
            "no incident stories of your own yet: add them with "
            "`workgraph agents career stories`"
        ]
    out = [f"{len(found)} of your incident stories, each with public postmortems "
           "of the same kind:"]  # fmt: skip
    for r in found:
        pats = ", ".join(r["patterns"]) or "no known failure pattern"
        out.append(f"\n{r['title']}\n  patterns: {pats}")
        for h in r["pairs"]:
            mark = "" if h["complete"] else " (outline incomplete)"
            out.append(f"  pairs with: {h['title']}{mark}\n    {h['url']}  "
                       f"shared: {', '.join(h['shared'])}")  # fmt: skip
        if not r["pairs"]:
            out.append(
                "  no public postmortem of this kind indexed yet"
                + (
                    ": the eng-blogs seed pack's postmortem collections are "
                    "still being read"
                    if pack_on
                    else ": add postmortem collections with "
                    "`workgraph agents study site sources --pack eng-blogs`"
                )
            )
    return out
