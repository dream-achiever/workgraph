# SPDX-License-Identifier: Apache-2.0
"""Reciprocal Rank Fusion: merge several ranked lists into one (ADR-0093 §2).

A dense (embedding) ranking and a keyword (BM25) ranking score on different
scales, so their scores cannot be added. RRF uses only each item's rank:
``score(d) = sum over lists of 1 / (k + rank)`` with ranks starting at 1
(Cormack, Clarke and Buettcher, SIGIR 2009; ``k = 60`` is the value from that
paper). An item missing from a list adds nothing for that list. Kept apart from
the notes index so the website index can fuse its rankings the same way.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Sequence

RRF_K = 60


def rrf[T: Hashable](rankings: Iterable[Sequence[T]], k: int = RRF_K) -> dict[T, float]:
    """Item -> fused score; a repeated item in one list counts once (best rank)."""
    if k < 0:
        raise ValueError("k: 0 or more")
    out: dict[T, float] = {}
    for ranking in rankings:
        seen: set[T] = set()
        for rank, item in enumerate(ranking, 1):
            if item in seen:
                continue
            seen.add(item)
            out[item] = out.get(item, 0.0) + 1.0 / (k + rank)
    return out


def fused_order[T: Hashable](
    rankings: Iterable[Sequence[T]],
    k: int = RRF_K,
    bonus: dict[T, float] | None = None,
) -> list[tuple[T, float]]:
    """(item, score) best first: RRF plus an optional per-item ``bonus``.

    Ties keep the order in which items first appear across the lists, so the
    result is stable for the same input.
    """
    scores = rrf(rankings, k)
    for item, extra in (bonus or {}).items():
        if item in scores:
            scores[item] += extra
    first = {item: n for n, item in enumerate(scores)}
    return sorted(scores.items(), key=lambda kv: (-kv[1], first[kv[0]]))
