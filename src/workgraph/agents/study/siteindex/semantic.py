# SPDX-License-Identifier: Apache-2.0
"""Semantic scoring: a page's meaning against the goal's topics (§39.4).

Word rules miss a page that teaches a topic in other words ("Raft leader
election" for *consensus*). With ``site_goal_semantic`` on, a local
embedding model turns each goal topic and each kept page (title, first
headings, start of its text) into vectors; the page's best cosine
similarity to a goal's topics moves its word score part of the way
(``LIFT``), never more than ``MAX_UP`` up or ``MAX_DOWN`` down. Pages
the person marked keep their mark.

Similarities differ between models, so each model is calibrated on your
own pages: ``lo``/``hi`` are the 50th and 95th percentiles of the best
similarities seen. Vectors are kept (page vectors in each site's
``page_vec``; topic vectors and calibration in ``siteindex/semantic.json``),
so scoring again after a goal change needs no model unless a topic is new.

Model work only runs inside the model hours on this Mac
(``localmodels.backend.make_runtime``); outside them, or without an
embedding model, every score stays the word score.
"""

from __future__ import annotations

import array
import hashlib
import json
import math
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import score, store
from workgraph.agents.study.siteindex.goal import W_LEARNED, Goal
from workgraph.state import write_text_atomic

Embed = Callable[[list[str]], list[list[float]]]
LIFT = 0.5
MAX_UP = 0.3
MAX_DOWN = 0.15
BATCH = 16
DEFAULT_CAL = (0.35, 0.7)
MIN_CAL_SAMPLES = 30


def path(paths: HubPaths) -> Path:
    return store.root(paths) / "semantic.json"


def page_text(title: str, heads: list[str], text: str) -> str:
    return f"{title}\n{' | '.join(heads[:8])}\n{text[:1200]}"


def _pack(vec: list[float]) -> bytes:
    return array.array("f", vec).tobytes()


def _unpack(blob: Any) -> list[float]:
    a = array.array("f")
    a.frombytes(bytes(blob))
    return list(a)


def _norm(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):  # another model's vector: compare what both have
        n = min(len(a), len(b))
        a, b = a[:n], b[:n]
    return math.sumprod(a, b)


class Semantic:
    """Topic vectors and calibration of one embedding model."""

    def __init__(
        self,
        model: str,
        topics: dict[str, list[float]] | None = None,
        cal: tuple[float, float] = DEFAULT_CAL,
    ) -> None:
        self.model = model
        self.topics = {k: _norm(v) for k, v in (topics or {}).items()}
        self.cal = cal
        self._known: tuple[Any, dict[str, float | None]] = (None, {})

    # -- persistence
    @classmethod
    def load(cls, paths: HubPaths, model: str) -> Semantic:
        try:
            data = json.loads(path(paths).read_text())
        except (OSError, ValueError):
            data = {}
        m = (data.get("models") or {}).get(model) or {}
        cal = m.get("cal") or DEFAULT_CAL
        return cls(model, m.get("topics") or {}, (float(cal[0]), float(cal[1])))

    @classmethod
    def last(cls, paths: HubPaths) -> Semantic | None:
        """The last model's vectors (scores stay steady outside model hours)."""
        try:
            model = str(json.loads(path(paths).read_text()).get("last") or "")
        except (OSError, ValueError, AttributeError):
            return None
        return cls.load(paths, model) if model else None

    def save(self, paths: HubPaths) -> None:
        try:
            data = json.loads(path(paths).read_text())
        except (OSError, ValueError):
            data = {}
        data["last"] = self.model
        models = data.setdefault("models", {})
        models[self.model] = {
            "topics": {k: [round(x, 5) for x in v] for k, v in self.topics.items()},
            "cal": list(self.cal),
        }
        p = path(paths)
        p.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(p, json.dumps(data))

    # -- vectors
    def ensure_topics(self, goals: list[Goal], embed: Embed) -> int:
        """Embed goal topics not seen yet; how many were new."""
        new = sorted(
            {
                str(t["label"])
                for g in goals
                for t in g.topics
                if float(t["w"]) > W_LEARNED + 0.01 and t["label"] not in self.topics
            }
        )
        for i in range(0, len(new), BATCH):
            part = new[i : i + BATCH]
            for lab, v in zip(part, embed(part), strict=True):
                self.topics[lab] = _norm(list(v))
        return len(new)

    def best_sim(self, goal: Goal, vec: list[float]) -> float | None:
        """Best cosine to the goal's topics; None when no topic has a vector."""
        sims = [
            cosine(self.topics[t["label"]], vec)
            for t in goal.topics
            if t["label"] in self.topics and float(t["w"]) > W_LEARNED + 0.01
        ]
        return max(sims) if sims else None

    def mapped(self, sim: float) -> float:
        lo, hi = self.cal
        return max(0.0, min(1.0, (sim - lo) / max(1e-6, hi - lo)))

    def meanings(self, goals: list[Goal], vec: list[float]) -> dict[str, float]:
        """How well the page's meaning fits each goal, 0..1."""
        sims = {g.name: self.best_sim(g, vec) for g in goals}
        self._known = (vec, sims)  # ``adjust`` asks for the same page next
        return {n: self.mapped(x) for n, x in sims.items() if x is not None}

    def adjust(
        self, goals: list[Goal], scores: dict[str, score.Score], vec: list[float]
    ) -> dict[str, score.Score]:
        """Move each goal's content score toward the page's meaning."""
        by = {g.name: g for g in goals}
        seen, sims = self._known
        known = sims if seen is vec else {}
        for name, s in scores.items():
            g = by.get(name)
            if g is None or any(w.startswith("marked") for w in s.why):
                continue
            sim = known[name] if name in known else self.best_sim(g, vec)
            if sim is None:
                continue
            target = self.mapped(sim)
            shift = max(-MAX_DOWN, min(MAX_UP, LIFT * (target - s.content)))
            if abs(shift) >= 0.01:
                s.content = max(0.0, min(1.0, s.content + shift))
                s.why.append(
                    f"meaning {sim:.2f} ({'+' if shift > 0 else ''}{shift:.2f})"
                )
        return scores

    def calibrate(self, goals: list[Goal], vecs: list[list[float]]) -> None:
        """lo/hi from the best similarities of these pages."""
        best = sorted(
            max((self.best_sim(g, v) or 0.0 for g in goals), default=0.0) for v in vecs
        )
        if len(best) < MIN_CAL_SAMPLES:
            return
        lo = best[len(best) // 2]
        hi = best[min(len(best) - 1, int(len(best) * 0.95))]
        if hi - lo >= 0.05:
            self.cal = (round(lo, 4), round(hi, 4))


def _sig(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def page_vec(con: sqlite3.Connection, url: str, model: str) -> list[float] | None:
    r = con.execute(
        "SELECT vec FROM page_vec WHERE url=? AND model=?", (url, model)
    ).fetchone()
    return _norm(_unpack(r[0])) if r else None


def embed_pages(
    con: sqlite3.Connection, sem: Semantic, embed: Embed, limit: int = 200
) -> list[str]:
    """Embed kept pages that have no current vector (best scores first)."""
    rows = con.execute(
        "SELECT p.url, p.title, p.headings, p.text, v.hash FROM pages p "
        "LEFT JOIN page_vec v ON v.url=p.url AND v.model=? "
        "WHERE p.status='ok' ORDER BY p.content DESC, p.url",
        (sem.model,),
    ).fetchall()
    todo = []
    for r in rows:
        try:
            heads = json.loads(r["headings"] or "[]")
        except ValueError:
            heads = []
        t = page_text(r["title"] or "", heads, r["text"] or "")
        if r["hash"] != _sig(t):
            todo.append((r["url"], t))
        if len(todo) >= limit:
            break
    done = []
    for i in range(0, len(todo), BATCH):
        part = todo[i : i + BATCH]
        for (u, t), v in zip(part, embed([t for _, t in part]), strict=True):
            con.execute(
                "INSERT OR REPLACE INTO page_vec(url, model, hash, vec) "
                "VALUES (?, ?, ?, ?)",
                (u, sem.model, _sig(t), _pack(list(v))),
            )
            done.append(u)
    return done


def all_vecs(con: sqlite3.Connection, model: str) -> list[list[float]]:
    return [
        _norm(_unpack(r[0]))
        for r in con.execute("SELECT vec FROM page_vec WHERE model=?", (model,))
    ]


def some_vecs(con: sqlite3.Connection, model: str, n: int) -> list[list[float]]:
    """Up to ``n`` page vectors, the same pages each time (by text hash
    order), so a day's calibration can be repeated."""
    return [
        _norm(_unpack(r[0]))
        for r in con.execute(
            "SELECT vec FROM page_vec WHERE model=? ORDER BY hash, url LIMIT ?",
            (model, n),
        )
    ]


EMBED_TIMEOUT = 300  # seconds one embedding call may wait for the model server


def embedder(
    paths: HubPaths, configured: str = "", deadline: float | None = None
) -> tuple[Embed | None, str, str]:
    """(embed function, model, why not): a local embedding model through the
    model-hours gate; None outside the hours or without one.

    ``deadline`` (``time.monotonic()``): no call waits past it, and a call
    after it raises ``TimeoutError`` at once. A scheduled site-index run waited
    on a busy model server (the pack writer held it) until the scheduler
    killed it (2026-12-18 15:30, exit 124 in ``sources_step``)."""
    try:
        from workgraph.agents.hub import model_hours as hours
        from workgraph.agents.localmodels.backend import make_runtime

        if not hours.allowed(paths):
            return None, "", "outside the model hours (or a work-from-home day)"
        rt = make_runtime(paths)
        names = [str(m.get("name") or m.get("model") or "") for m in rt.installed()]
    except Exception as exc:  # no runtime, refused, network
        report.exception("study-sites", "embedder", exc, expected=report.MODEL_ERRORS)
        return None, "", f"local models unavailable: {type(exc).__name__}"
    model = configured or next((n for n in names if "embed" in n.lower()), "")
    if not model:
        return None, "", "no embedding model installed (e.g. qwen3-embedding:0.6b)"

    def embed(texts: list[str]) -> list[list[float]]:
        timeout: float = EMBED_TIMEOUT
        if deadline is not None:
            import time

            timeout = min(timeout, deadline - time.monotonic())
            if timeout < 1:
                raise TimeoutError("embedding: this run's time is up")
        return [list(v) for v in rt.embed(model, texts, timeout=timeout)]

    return embed, model, ""


def rescore_pages(
    con: sqlite3.Connection, goals: list[Goal], sem: Semantic, urls: list[str]
) -> int:
    """Score ``urls`` again (words, then meaning); pages moved to relevant."""
    from workgraph.agents.study.siteindex import frontier, goal_flow
    from workgraph.agents.study.siteindex.goal import version

    ver, up = version(goals), 0
    with goal_flow.track(con):  # moves the goal counts, reads nothing
        for u in urls:
            row = frontier._row(con, u)
            if not row:
                continue
            before = score.best(score.page(goals, row)).content
            scores = frontier._scores(con, goals, row, sem)
            b = frontier.save_scores(con, u, scores, ver)
            up += int(before < score.RELEVANT <= b.content)
    return up
