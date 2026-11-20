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


def _is_embed(name: str) -> bool:
    return "embed" in name.lower()


def _is_base(name: str) -> bool:
    tag = name.rsplit(":", 1)[-1].lower()
    return tag == "base" or tag.endswith("-base") or "-base-" in tag


def family(name: str) -> str:
    """``qwen3.5:9b`` -> ``qwen``; ``gpt-oss:20b`` -> ``gpt-oss``."""
    repo = name.split(":", 1)[0].rsplit("/", 1)[-1].lower()
    return re.sub(r"[\d.]+$", "", repo).rstrip("-_") or repo


def pick(installed: list[dict[str, Any]], configured: dict[str, str]) -> Roles:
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
    foreign = [n for n in others if family(n) != family(writer)]
    reviewer = configured.get("reviewer") or (foreign or others or [writer])[0]
    embedder = configured.get("embedder") or (embeds[0] if embeds else "")
    if not writer:
        raise ValueError(
            "no local chat model installed; pull one first, e.g. "
            "`workgraph agents models pull qwen3.5:9b`"
        )
    return Roles(writer, reviewer, embedder, skipped)
