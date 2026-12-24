# SPDX-License-Identifier: Apache-2.0
"""The built-in catalog of learning sites, by field (``sites-catalog.toml``).

Small, practitioner-written sites are hard to find and easy to forget; the
catalog lists ones that were checked to give readable articles, grouped by
topic (databases, distributed-systems, llm, scale, java, ...). ``--add`` puts
a topic's sites into your ``sites.json``; a site you already configured is
left as you set it.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.learnsites import sites

# in the study folder (ADR-0110)
BUILTIN = Path(__file__).parent.parent / "sites-catalog.toml"


def load(path: Path = BUILTIN) -> list[dict[str, Any]]:
    """Catalog rows ``{url, paths, tier, topics, why}``; bad rows skipped."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8")).get("site") or []
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return []
    out = []
    for row in raw:
        if not isinstance(row, dict) or not sites.host_of(str(row.get("url") or "")):
            continue
        tier = str(row.get("tier") or "expert")
        out.append(
            {
                "url": str(row["url"]),
                "paths": [str(p) for p in row.get("paths") or []],
                "tier": tier if tier in sites.TIERS else "expert",
                "topics": [str(t).lower() for t in row.get("topics") or []],
                "why": str(row.get("why") or ""),
            }
        )
    return out


def fields(path: Path = BUILTIN) -> dict[str, set[str]]:
    """Field -> the words that put a concept in it (``[[field]]`` rows)."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8")).get("field") or []
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return {}
    out: dict[str, set[str]] = {}
    for row in raw:
        if isinstance(row, dict) and row.get("name"):
            words = {str(w).lower() for w in row.get("words") or []}
            out.setdefault(str(row["name"]).lower(), set()).update(words)
    return out


def fields_of(text: str, table: dict[str, set[str]]) -> dict[str, int]:
    """Fields whose words occur in ``text`` (whole words), with hit counts."""
    import re

    have = set(re.findall(r"[a-z0-9][a-z0-9+#-]*", text.lower()))
    have |= {w.rstrip("s") for w in have}  # "indexes" ~ "index"
    out = {f: len(words & have) for f, words in table.items()}
    return {f: n for f, n in out.items() if n}


def topics(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Topic -> number of sites, biggest first."""
    count: dict[str, int] = {}
    for row in rows:
        for t in row["topics"]:
            count[t] = count.get(t, 0) + 1
    return dict(sorted(count.items(), key=lambda kv: (-kv[1], kv[0])))


def pick(rows: list[dict[str, Any]], wanted: list[str]) -> list[dict[str, Any]]:
    """Rows in any of the ``wanted`` topics (``all`` for every row)."""
    want = {w.lower() for w in wanted}
    if "all" in want:
        return list(rows)
    unknown = want - set(topics(rows))
    if unknown:
        raise ValueError(
            f"unknown topic(s): {', '.join(sorted(unknown))}; "
            f"known: {', '.join(topics(rows))}"
        )
    return [r for r in rows if want & set(r["topics"])]


def add(paths: HubPaths, rows: list[dict[str, Any]]) -> tuple[int, int]:
    """Configure ``rows``; ``(added, already configured)``."""
    have = {sites.host_of(s["url"]) for s in sites.load(paths)}
    added = kept = 0
    for row in rows:
        if sites.host_of(row["url"]) in have:
            kept += 1
            continue
        sites.add(paths, row["url"], row["paths"], row["tier"])
        have.add(sites.host_of(row["url"]))
        added += 1
    return added, kept
