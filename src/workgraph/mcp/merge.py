# SPDX-License-Identifier: Apache-2.0
"""Lexical merge of per-repo CLI snippets (no embeddings / no LLM)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_TOKEN = re.compile(r"[a-zA-Z0-9_./:-]+")


@dataclass(frozen=True, slots=True)
class Snippet:
    """One scored text chunk from a provider CLI."""

    repo: str
    provider: str  # codegraph | graphify
    text: str
    score: float


def tokenize(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN.findall(text) if len(t) > 1}


def lexical_score(query: str, text: str) -> float:
    """Simple term overlap score (query tokens present in text)."""
    q = tokenize(query)
    if not q:
        return 0.0
    t = tokenize(text)
    if not t:
        return 0.0
    hit = len(q & t)
    return hit / len(q)


def merge_snippets(
    snippets: list[Snippet],
    *,
    query: str,
    char_budget: int = 24_000,
) -> list[Snippet]:
    """Dedupe, re-score, sort, and truncate to an approximate token budget.

    ``char_budget`` approximates tokens (~4 chars/token). No embeddings.
    """
    # Re-score with query for consistent ranking across providers.
    rescored = [
        Snippet(
            repo=s.repo,
            provider=s.provider,
            text=s.text.strip(),
            score=max(s.score, lexical_score(query, s.text)),
        )
        for s in snippets
        if s.text.strip()
    ]
    # Dedup by normalized text fingerprint.
    seen: set[str] = set()
    unique: list[Snippet] = []
    for s in sorted(rescored, key=lambda x: (-x.score, x.repo, x.provider)):
        key = re.sub(r"\s+", " ", s.text.lower())[:500]
        if key in seen:
            continue
        seen.add(key)
        unique.append(s)

    out: list[Snippet] = []
    used = 0
    for s in unique:
        cost = len(s.text) + 64
        if out and used + cost > char_budget:
            break
        out.append(s)
        used += cost
    return out


def format_merged(
    *,
    group_name: str,
    freshness_lines: list[str],
    snippets: list[Snippet],
    query: str,
) -> str:
    """Render the Phase 1.5 response body."""
    lines: list[str] = [
        f"workgraph_context group={group_name}",
        f"query={query!r}",
        "",
        "## Freshness (ADR-0017 — commit-only sync)",
        *freshness_lines,
        "",
        "## Context (lexical merge; no embeddings / no LLM)",
    ]
    if not snippets:
        lines.append("(no snippets from codegraph/graphify CLIs)")
        return "\n".join(lines)

    by_repo: dict[str, list[Snippet]] = {}
    for s in snippets:
        by_repo.setdefault(s.repo, []).append(s)

    for repo, items in by_repo.items():
        lines.append(f"### {repo}")
        for s in items:
            lines.append(f"[{s.provider} score={s.score:.2f}]")
            lines.append(s.text)
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
