# SPDX-License-Identifier: Apache-2.0
"""Lexical merge of per-repo CLI snippets (no embeddings / no LLM)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

_TOKEN = re.compile(r"[a-zA-Z0-9_./:-]+")


@dataclass(frozen=True, slots=True)
class Snippet:
    """One scored text chunk from a provider CLI."""

    repo: str
    provider: str  # codegraph | graphify | cross_repo_edge
    text: str
    score: float
    also_matched: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MergeResult:
    """Snippets kept after merge, plus budget-omission accounting (ADR-0030)."""

    snippets: list[Snippet]
    omitted_by_repo: Mapping[str, int] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.snippets)

    def __getitem__(self, index: int) -> Snippet:
        return self.snippets[index]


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


def _fingerprint(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower())[:500]


def _provider_rank(provider: str) -> int:
    return 0 if provider == "cross_repo_edge" else 1


def _rank_key(s: Snippet, *, first_seen: Mapping[str, int]) -> tuple[float, int, int]:
    """Score-first ordering; never use repo name (Investigation 011 H3 / ADR-0030)."""
    return (-s.score, _provider_rank(s.provider), first_seen.get(s.repo, 10**9))


def merge_snippets(
    snippets: list[Snippet],
    *,
    query: str,
    char_budget: int = 24_000,
    rescore: bool = True,
) -> MergeResult:
    """Dedupe, fairness-fill, and truncate to an approximate token budget.

    ``char_budget`` approximates tokens (~4 chars/token). No embeddings.

    When ``rescore`` is True (default), re-apply :func:`lexical_score` and
    take ``max(existing, lexical)``. Pass ``rescore=False`` when the caller
    already applied Decision 026 fusion (``lexical + edge_boost``).

    ADR-0030: global fingerprint dedup annotates ``also_matched``; fill is
    fairness-floor then greedy (no alphabetical repo tie-break); omitted
    counts are returned for :func:`format_merged`.
    """
    if rescore:
        rescored = [
            Snippet(
                repo=s.repo,
                provider=s.provider,
                text=s.text.strip(),
                score=max(s.score, lexical_score(query, s.text)),
                also_matched=s.also_matched,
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
                also_matched=s.also_matched,
            )
            for s in snippets
            if s.text.strip()
        ]

    first_seen: dict[str, int] = {}
    for i, s in enumerate(rescored):
        first_seen.setdefault(s.repo, i)

    # Global fingerprint dedup; annotate cross-repo collisions (ADR-0030 A4).
    by_fp: dict[str, Snippet] = {}
    also: dict[str, list[str]] = {}
    for s in sorted(rescored, key=lambda x: _rank_key(x, first_seen=first_seen)):
        fp = _fingerprint(s.text)
        if fp not in by_fp:
            by_fp[fp] = s
            also[fp] = []
            continue
        keeper = by_fp[fp]
        if s.repo != keeper.repo and s.repo not in also[fp]:
            also[fp].append(s.repo)

    unique: list[Snippet] = []
    for fp, s in by_fp.items():
        matched = tuple(sorted(also.get(fp, ())))
        if matched:
            unique.append(
                Snippet(
                    repo=s.repo,
                    provider=s.provider,
                    text=s.text,
                    score=s.score,
                    also_matched=matched,
                )
            )
        else:
            unique.append(s)

    # Fairness floor: one best snippet per repo, then greedy by score.
    by_repo: dict[str, list[Snippet]] = {}
    for s in unique:
        by_repo.setdefault(s.repo, []).append(s)
    for repo in by_repo:
        by_repo[repo].sort(key=lambda x: _rank_key(x, first_seen=first_seen))

    floor: list[Snippet] = []
    leftovers: list[Snippet] = []
    for _repo, items in by_repo.items():
        floor.append(items[0])
        leftovers.extend(items[1:])
    floor.sort(key=lambda x: _rank_key(x, first_seen=first_seen))
    leftovers.sort(key=lambda x: _rank_key(x, first_seen=first_seen))

    out: list[Snippet] = []
    used = 0
    kept_keys: set[tuple[str, str, str]] = set()

    def _key(s: Snippet) -> tuple[str, str, str]:
        return (s.repo, s.provider, s.text)

    def _try_add(s: Snippet) -> bool:
        nonlocal used
        cost = len(s.text) + 64
        if out and used + cost > char_budget:
            return False
        out.append(s)
        used += cost
        kept_keys.add(_key(s))
        return True

    for s in floor:
        _try_add(s)
    for s in leftovers:
        if _key(s) in kept_keys:
            continue
        _try_add(s)

    omitted: dict[str, int] = {}
    for s in unique:
        if _key(s) in kept_keys:
            continue
        omitted[s.repo] = omitted.get(s.repo, 0) + 1

    return MergeResult(snippets=out, omitted_by_repo=dict(sorted(omitted.items())))


def format_budget_omission(omitted_by_repo: Mapping[str, int]) -> str | None:
    """Principle 7 banner for Investigation 011 H1 / ADR-0030 A2."""
    if not omitted_by_repo:
        return None
    total = sum(omitted_by_repo.values())
    parts = [f"{repo}(-{n})" for repo, n in omitted_by_repo.items()]
    return f"# {total} snippets omitted for budget: {', '.join(parts)}"


def format_merged(
    *,
    group_name: str,
    freshness_lines: list[str],
    snippets: Sequence[Snippet],
    query: str,
    omitted_by_repo: Mapping[str, int] | None = None,
    roles_by_repo: Mapping[str, str] | None = None,
) -> str:
    """Render the workgraph_context response body (Phase 1.5 / 5a / ADR-0030).

    ``roles_by_repo`` (product plan B5.1) adds ``role=`` to each repo heading
    and hit header; repos missing from it are developer checkouts.
    """
    lines: list[str] = [
        f"workgraph_context group={group_name}",
        f"query={query!r}",
        "",
        "## Freshness (ADR-0017 — commit-only sync)",
        *freshness_lines,
        "",
        "## Context (edge-aware lexical merge; no embeddings / no LLM)",
        "# provenance: source=cli (codegraph|graphify) vs source=edge_store "
        "(cross_repo_edge — evidence-derived, not CLI/repo text) vs "
        "source=local_file (docs — local ADR/decision Markdown, not CLI output)",
    ]
    omission = format_budget_omission(omitted_by_repo or {})
    if omission:
        lines.append(omission)
    if not snippets:
        lines.append("(no snippets from codegraph/graphify CLIs)")
        return "\n".join(lines)

    by_repo: dict[str, list[Snippet]] = {}
    for s in snippets:
        by_repo.setdefault(s.repo, []).append(s)

    for repo, items in by_repo.items():
        role = None
        if roles_by_repo is not None:
            role = roles_by_repo.get(repo, "developer")
        lines.append(f"### {repo}" + (f" role={role}" if role else ""))
        for s in items:
            lines.append(f"[{_format_snippet_header(s, role=role)}]")
            lines.append(s.text)
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _format_snippet_header(s: Snippet, *, role: str | None = None) -> str:
    """Principle 7: mark edge-store evidence vs CLI-sourced hits; ADR-0030 dedup."""
    if s.provider == "cross_repo_edge":
        base = f"{s.provider} source=edge_store score={s.score:.2f}"
    elif s.provider == "docs":
        base = f"{s.provider} source=local_file score={s.score:.2f}"
    else:
        base = f"{s.provider} source=cli score={s.score:.2f}"
    if role:
        base += f" role={role}"
    if s.also_matched:
        base += f" also_matched_in={','.join(s.also_matched)}"
    return base
