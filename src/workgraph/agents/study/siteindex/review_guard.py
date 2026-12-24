# SPDX-License-Identifier: Apache-2.0
"""Guardrails on the local model's "remove" verdicts (ADR-0077 §39).

Two small models once agreed to remove howtodoinjava.com ("Complete Java
Servlets Tutorial") as "low quality". The model only sees a host name and a
few bookmark titles, so a model vote alone must never remove a site the
person's own bookmarks show is about programming. Rules, in order:

1. Evidence veto: a bookmarked title of the site itself (not a search-result
   page) names programming or CS content -> the site stays.
2. Subjective reasons (``lowquality``) never remove: quality cannot be seen
   from titles.
3. A site bookmarked ``OFTEN`` times or more is only proposed (``# KEEP``),
   never removed automatically.
4. At most ``DAILY_CAP`` model removals a day; the rest are proposed, so one
   bad model run cannot empty the list.

Proposed sites are listed like borderline ones: kept unless the person deletes
the ``# KEEP`` prefix and runs ``--skip-from``.
"""

from __future__ import annotations

import re
from typing import Any

OFTEN = 5
DAILY_CAP = 10
SUBJECTIVE = frozenset({"lowquality"})
CHECK = (
    "model_check",
    "PROPOSED by a local model, not removed (guardrail) - kept unless you"
    " delete the '# KEEP ' prefix",
)

# Strong evidence only: words that name programming or CS content. Broad words
# ("guide", "data", "learn", "web") are left out on purpose.
STRONG = re.compile(
    r"\b(programming|programmer|coding|software|developers?|algorithms?"
    r"|data ?structures?|leetcode|system design|design patterns?|tutorials?"
    r"|python|java|javascript|typescript|golang|rust|c\+\+|kotlin|swift|scala"
    r"|php|ruby|sql|mysql|postgres\w*|mongodb|redis|kafka|linux|docker"
    r"|kubernetes|microservices?|spring( boot)?|hibernate|jvm|servlets?|jdbc"
    r"|junit|maven|gradle|react|angular|node\.?js|django|flask|api|sdk"
    r"|compilers?|operating systems?|machine learning|deep learning|llms?"
    r"|interview questions?|coding interview|computer science)\b",
    re.I,
)

# A search engine's result page names the query, not the site's content.
SEARCH = re.compile(
    r"\s[-\u2013|]\s*(google search|bing|duckduckgo|yahoo search|search results?)\s*$",
    re.I,
)


def evidence(titles: list[str]) -> bool:
    """A bookmarked title of the site itself names programming or CS."""
    return any(STRONG.search(t) and not SEARCH.search(t) for t in titles)


def verdict(site: dict[str, Any], titles: list[str], model_key: str) -> str:
    """What a model "remove" becomes: "" (kept), ``CHECK`` or ``model_key``."""
    if evidence(titles):
        return ""
    if int(site.get("bookmarks") or 0) >= OFTEN:
        return CHECK[0]
    return model_key


def cap(
    found: dict[str, list[Any]],
    model_key: str,
    removed_today: int,
) -> dict[str, list[Any]]:
    """Move model removals over today's cap to ``CHECK`` (in rank order)."""
    rows = found.get(model_key) or []
    room = max(0, DAILY_CAP - removed_today)
    if len(rows) <= room:
        return found
    out = dict(found)
    out[model_key] = rows[:room]
    out[CHECK[0]] = sorted([*(found.get(CHECK[0]) or []), *rows[room:]],
                           key=lambda r: r[0])  # fmt: skip
    if not out[model_key]:
        del out[model_key]
    return out
