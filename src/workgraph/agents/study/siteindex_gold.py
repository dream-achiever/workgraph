# SPDX-License-Identifier: Apache-2.0
"""How well the index judges pages: your marks are the answers (§39.4).

Every page you marked (``study site mark URL useful|not-useful``) is a
labelled example. ``evaluate`` scores each one again *without* its mark
(the scorer never sees the answer) and counts: useful pages it calls
relevant (true positives), not-useful pages it calls relevant (false
positives) and so on, giving precision and recall. Each run is kept in
``siteindex/eval.jsonl``; ``regressed`` compares with the previous run, so
a change to the rules, presets or semantic scoring that makes judging worse
is seen at once.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store
from workgraph.state import append_text

DROP = 0.1  # a fall in precision or recall larger than this is a regression
MIN_LABELS = 5


def path(paths: HubPaths) -> Path:
    return store.root(paths) / "eval.jsonl"


def _blind(goals: list[gm.Goal]) -> list[gm.Goal]:
    out = []
    for g in goals:
        b = copy.deepcopy(g)
        b.useful, b.not_useful = [], []
        b.topics = [t for t in b.topics if float(t["w"]) > gm.W_LEARNED + 0.01]
        out.append(b)
    return out


def evaluate(paths: HubPaths, goals: list[gm.Goal], sem: Any = None) -> dict[str, Any]:
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study.siteindex_coverage import db_host

    marks = gm._read(gm.feedback_path(paths)).get("marks") or {}
    blind = _blind(goals)
    by = {g.name: g for g in blind}
    c = {"tp": 0, "fp": 0, "fn": 0, "tn": 0, "unread": 0}
    wrong: list[dict[str, Any]] = []
    for url, row in sorted(marks.items()):
        verdict = row.get("mark")
        if verdict not in ("useful", "not-useful"):
            continue
        want = [by[row["goal"]]] if row.get("goal") in by else blind
        host = db_host(paths, url)
        if not host or not want:
            c["unread"] += 1
            continue
        try:
            with store.connect(paths, host, create=False) as con:
                r = frontier._row(con, url)
                if not r:
                    c["unread"] += 1
                    continue
                best = score.best(frontier._scores(con, want, r, sem)).content
        except (OSError, sqlite3.Error):
            c["unread"] += 1
            continue
        said = best >= score.RELEVANT
        key = (
            ("tp" if said else "fn")
            if verdict == "useful"
            else ("fp" if said else "tn")
        )
        c[key] += 1
        if key in ("fp", "fn"):
            wrong.append({"url": url, "mark": verdict, "score": round(best, 2)})
    n = c["tp"] + c["fp"] + c["fn"] + c["tn"]
    prec = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else None
    rec = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else None
    return {
        **c,
        "labels": n,
        "precision": round(prec, 3) if prec is not None else None,
        "recall": round(rec, 3) if rec is not None else None,
        "wrong": wrong[:20],
        "goal_ver": gm.version(goals),
        "semantic": bool(sem),
    }


def history(paths: HubPaths) -> list[dict[str, Any]]:
    out = []
    try:
        for line in path(paths).read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    return out


def record(paths: HubPaths, result: dict[str, Any], day: dt.date | None = None) -> None:
    p = path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    row = {k: v for k, v in result.items() if k != "wrong"}
    row["day"] = (day or clock.today()).isoformat()
    append_text(p, json.dumps(row, sort_keys=True) + "\n")


def regressed(now: dict[str, Any], before: dict[str, Any] | None) -> list[str]:
    """What got worse since ``before`` (nothing with too few labels)."""
    if not before or now.get("labels", 0) < MIN_LABELS:
        return []
    out = []
    for k in ("precision", "recall"):
        a, b = before.get(k), now.get(k)
        if a is not None and b is not None and a - b > DROP:
            out.append(f"{k} fell from {a:.2f} to {b:.2f}")
    return out
