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
    rescore: bool = True,
) -> list[Snippet]:
    """Dedupe, sort, and truncate to an approximate token budget.

    ``char_budget`` approximates tokens (~4 chars/token). No embeddings.

    When ``rescore`` is True (default), re-apply :func:`lexical_score` and
    take ``max(existing, lexical)``. Pass ``rescore=False`` when the caller
    already applied Decision 026 fusion (``lexical + edge_boost``).
    """
    if rescore:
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
    else:
        rescored = [
            Snippet(
                repo=s.repo,
                provider=s.provider,
                text=s.text.strip(),
                score=s.score,
            )
            for s in snippets
            if s.text.strip()
        ]
    # Dedup by normalized text fingerprint.
    seen: set[str] = set()
    unique: list[Snippet] = []
    for s in sorted(
        rescored,
        key=lambda x: (
            -x.score,
            0 if x.provider == "cross_repo_edge" else 1,
            x.repo,
            x.provider,
        ),
    ):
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
    """Render the workgraph_context response body (Phase 1.5 / 5a)."""
    lines: list[str] = [
        f"workgraph_context group={group_name}",
        f"query={query!r}",
        "",
        "## Freshness (ADR-0017 — commit-only sync)",
        *freshness_lines,
        "",
        "## Context (edge-aware lexical merge; no embeddings / no LLM)",
        "# provenance: source=cli (codegraph|graphify) vs source=edge_store "
        "(cross_repo_edge — evidence-derived, not CLI/repo text)",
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
            lines.append(f"[{_format_snippet_header(s)}]")
            lines.append(s.text)
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _format_snippet_header(s: Snippet) -> str:
    """Principle 7: mark edge-store evidence vs CLI-sourced hits."""
    if s.provider == "cross_repo_edge":
        return f"{s.provider} source=edge_store score={s.score:.2f}"
    return f"{s.provider} source=cli score={s.score:.2f}"
