# SPDX-License-Identifier: Apache-2.0
"""Pick the writer, reviewer and embedder from the installed local models.

writer   = the largest chat model (writes the overview and the answers, and
           judges the reviewer's claims)
reviewer = the largest chat model of another family (checks each answer and
           the note fixes). Another family makes different mistakes, so a claim
           both models accept is far more likely true; a small reviewer from the
           same family mostly adds its own errors. Without another family: the
           largest other model.
embedder = a model whose name says ``embed`` (keeps concepts from repeating)
panel    = every reviewer that checks each answer: all other chat models,
           other families first, then larger first, at most ``size`` of them
           (0 = all). The first one is ``reviewer``.

Self-tuning: ``reliability`` (from the quality ledger, ``improve.stats``) benches
a reviewer whose claims the judge rejected too often (``BENCH_SHARE`` of them
over at least ``BENCH_MIN_ANSWERS`` answers): it mostly adds noise, so it leaves
the panel until a later model or more data changes that. A benched model is
kept only when nothing else is left.

Base (completion-only) models cannot follow instructions and cloud tags run
remotely, so both are skipped. A name set in config always wins.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from workgraph.agents.localmodels.runtime import is_cloud_tag


@dataclass(frozen=True)
class Roles:
    writer: str
    reviewer: str
    embedder: str
    skipped: tuple[str, ...] = ()
    panel: tuple[str, ...] = ()
    benched: tuple[str, ...] = ()

    @property
    def reviewers(self) -> tuple[str, ...]:
        return self.panel or ((self.reviewer,) if self.reviewer else ())


BENCH_MIN_ANSWERS = 10
BENCH_SHARE = 0.6


def rejected_share(s: dict[str, int]) -> float:
    claims = int(s.get("confirmed", 0)) + int(s.get("rejected", 0))
    return int(s.get("rejected", 0)) / claims if claims else 0.0


def unreliable(s: dict[str, int] | None) -> bool:
    return bool(
        s
        and int(s.get("answers", 0)) >= BENCH_MIN_ANSWERS
        and rejected_share(s) >= BENCH_SHARE
    )


def _is_embed(name: str) -> bool:
    return "embed" in name.lower()


def _is_base(name: str) -> bool:
    tag = name.rsplit(":", 1)[-1].lower()
    return tag == "base" or tag.endswith("-base") or "-base-" in tag


def family(name: str) -> str:
    """``qwen3.5:9b`` -> ``qwen``; ``gpt-oss:20b`` -> ``gpt-oss``."""
    repo = name.split(":", 1)[0].rsplit("/", 1)[-1].lower()
    return re.sub(r"[\d.]+$", "", repo).rstrip("-_") or repo


def pick(
    installed: list[dict[str, Any]],
    configured: dict[str, str],
    reliability: dict[str, dict[str, int]] | None = None,
    size: int = 1,
) -> Roles:
    names = {
        str(m.get("name") or m.get("model") or ""): int(m.get("size") or 0)
        for m in installed
    }
    names.pop("", None)
    local = {n: s for n, s in names.items() if not is_cloud_tag(n)}
    chat = sorted(
        ((s, n) for n, s in local.items() if not _is_embed(n) and not _is_base(n)),
        reverse=True,
    )
    embeds = sorted(n for n in local if _is_embed(n))
    skipped = tuple(
        sorted(n for n in names if n not in {c[1] for c in chat} and n not in embeds)
    )
    writer = configured.get("writer") or (chat[0][1] if chat else "")
    others = [n for _, n in chat if n != writer]  # largest first
    rel = reliability or {}
    benched = tuple(n for n in others if unreliable(rel.get(n)))
    usable = [n for n in others if n not in benched] or others
    # other families first (they make different mistakes), then larger first
    ranked = sorted(usable, key=lambda n: family(n) == family(writer))
    if configured.get("reviewer"):
        first = configured["reviewer"]
        ranked = [first] + [n for n in ranked if n != first]
    ranked = ranked or [writer]
    panel = tuple(ranked if size <= 0 else ranked[: max(1, size)])
    embedder = configured.get("embedder") or (embeds[0] if embeds else "")
    if not writer:
        raise ValueError(
            "no local chat model installed; pull one first, e.g. "
            "`workgraph agents models pull qwen3.5:9b`"
        )
    return Roles(writer, panel[0], embedder, skipped, panel, benched)
