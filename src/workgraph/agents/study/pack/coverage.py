# SPDX-License-Identifier: Apache-2.0
"""How well the developer's notes cover each curriculum concept.

Each concept name is embedded and compared with every notes chunk; the best
score gives a level: ``strong``, ``thin`` or ``missing``. Results are cached
in ``~/.agents/study/coverage.json`` and recomputed only when the notes index
or the concept list changes. ``rank`` lets the curriculum pick weak areas
first. Pure Python: vectors are compared on their first ``DIMS`` values
(Matryoshka embeddings keep most of their quality when cut).
"""

from __future__ import annotations

import array
import hashlib
import heapq
import json
import math
import operator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub.curriculum import Role
from workgraph.agents.study.config import read_obj, study_dir
from workgraph.agents.study.notes import kb
from workgraph.state import write_text_atomic

DIMS = 96
RERANK = 40  # dense candidates per concept that get the keyword bonus
STRONG, THIN = 0.82, 0.72  # hybrid scores on real notes; see ADR-0077 §10


@dataclass(frozen=True)
class Cover:
    role: str
    concept: str
    score: float
    file: str
    heading: str

    @property
    def level(self) -> str:
        if self.score >= STRONG:
            return "strong"
        return "thin" if self.score >= THIN else "missing"


def cache_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "coverage.json"


def _cut(v: list[float] | array.array[float]) -> list[float]:
    v = list(v[:DIMS])
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _key(meta: dict[str, Any], concepts: list[tuple[str, str]]) -> str:
    h = hashlib.sha1()
    h.update(json.dumps(sorted(meta.get("files", {}).items())).encode())
    h.update(json.dumps(concepts).encode())
    h.update(f"{DIMS}:{kb.LEX_WEIGHT}:{RERANK}".encode())
    return h.hexdigest()


def compute(
    paths: HubPaths, roles: dict[str, Role], order: list[str], embed: kb.Embed
) -> list[Cover]:
    meta, vecs = kb.load_index(paths)
    concepts = [(r, c) for r in order if r in roles for c in roles[r].concepts]
    if not concepts:
        return []
    key = _key(meta, concepts)
    cached = _load(paths)
    if cached.get("key") == key:
        return [Cover(**row) for row in cached["rows"]]
    rows: list[Cover] = []
    if meta["chunks"]:
        names = [c for _, c in concepts]
        qs: list[list[float]] = []
        for start in range(0, len(names), kb.BATCH):
            qs += [_cut(v) for v in embed(names[start : start + kb.BATCH])]
        words = [kb.terms(c) for c in names]
        top: list[list[tuple[float, int]]] = [[] for _ in qs]
        stride = kb.dims_of(meta)  # the index's own vector size
        for i in range(len(meta["chunks"])):
            row = _cut(vecs[i * stride : i * stride + DIMS])
            for j, q in enumerate(qs):
                s = sum(map(operator.mul, q, row))
                if len(top[j]) < RERANK or s > top[j][0][0]:
                    heapq.heappush(top[j], (s, i))
                    if len(top[j]) > RERANK:
                        heapq.heappop(top[j])
        best = []
        for j, cand in enumerate(top):  # same hybrid score as search
            scored = [
                (
                    s
                    + kb.LEX_WEIGHT
                    * kb.lexical(
                        words[j],
                        meta["chunks"][i]["heading"],
                        meta["chunks"][i]["text"],
                    ),
                    i,
                )
                for s, i in cand
            ]
            best.append(max(scored) if scored else (-1.0, -1))
        for (role, concept), (score, i) in zip(concepts, best, strict=True):
            c = meta["chunks"][i] if i >= 0 else {"file": "", "heading": ""}
            rows.append(Cover(role, concept, round(score, 3), c["file"], c["heading"]))
    else:
        rows = [Cover(r, c, 0.0, "", "") for r, c in concepts]
    _store(paths, key, rows)
    return rows


def _load(paths: HubPaths) -> dict[str, Any]:
    return read_obj(cache_path(paths))


def _store(paths: HubPaths, key: str, rows: list[Cover]) -> None:
    path = cache_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        path, json.dumps({"key": key, "rows": [r.__dict__ for r in rows]}, indent=1)
    )


def cached_rows(paths: HubPaths) -> list[dict[str, Any]]:
    """The last computed rows (role, concept, score, file, heading)."""
    return [dict(r) for r in _load(paths).get("rows") or []]


def cached_scores(paths: HubPaths) -> dict[str, float]:
    """concept (lower case) -> score from the last computation, for ranking."""
    rows = _load(paths).get("rows") or []
    return {str(r["concept"]).lower(): float(r["score"]) for r in rows}


def markdown(rows: list[Cover], out_dir: Path, day: str) -> str:
    """``COVERAGE.md`` for the notes folder: weakest first per role."""
    import os

    lines = [
        "# Notes coverage",
        "",
        f"*{day} · how well your notes cover each concept in your study roles, "
        "by meaning (local embeddings). Weakest first; the daily study picks "
        "weak concepts first.*",
        "",
        f"strong ≥ {STRONG} · thin ≥ {THIN} · missing below",
        "",
    ]
    by_role: dict[str, list[Cover]] = {}
    for r in rows:
        by_role.setdefault(r.role, []).append(r)
    for role, items in by_role.items():
        counts = {
            lvl: sum(1 for i in items if i.level == lvl)
            for lvl in ("strong", "thin", "missing")
        }
        lines += [
            f"## {role}",
            "",
            f"{counts['strong']} strong · {counts['thin']} thin · "
            f"{counts['missing']} missing",
            "",
            "| Concept | Level | Score | Closest note |",
            "| --- | --- | --- | --- |",
        ]
        for c in sorted(items, key=lambda x: x.score):
            where = ""
            if c.file:
                rel = os.path.relpath(c.file, out_dir).replace(" ", "%20")
                where = f"[{Path(c.file).name}]({rel})"
                if c.heading:
                    where += f" / {c.heading.replace('|', '/')}"
            lines.append(f"| {c.concept} | {c.level} | {c.score:.2f} | {where} |")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
