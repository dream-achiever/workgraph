# SPDX-License-Identifier: Apache-2.0
"""Optional: a local model judges pages the rules find borderline (ADR-0077 §39).

Only pages whose content score is in ``siteindex_score.BORDER`` are asked
about, in batches, from their title and first headings. The model's 0-3
rating can move a score by at most ``MAX_SHIFT``: it never removes a page,
never touches a page the person marked, and the rules' reasons stay beside
the model's. Off by default (``site_goal_model``); models run on this Mac
only and background runs wait for the model hours (``make_runtime``).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_goal import Goal

BATCH = 15
MAX_SHIFT = 0.2
SYSTEM = (
    "You rate how useful web pages are for a learner's goal. Use only the "
    "page titles and headings given. 0 = unrelated, 1 = mentions it, "
    "2 = useful, 3 = directly teaches the goal."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "pages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"n": {"type": "integer"}, "score": {"type": "integer"}},
                "required": ["n", "score"],
            },
        }
    },
    "required": ["pages"],
}


def prompt(goal: Goal, pages: list[tuple[str, str]]) -> str:
    topics = ", ".join(t["label"] for t in goal.topics[:25])
    lines = [f"Goal: {goal.text or goal.name}", f"Goal topics: {topics}", "Pages:"]
    lines += [f"{i}. {title[:160]}" for i, (_, title) in enumerate(pages, 1)]
    return "\n".join(lines)


def parse(text: str, n: int) -> dict[int, int]:
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start : end + 1]) if start >= 0 else {}
    except ValueError:
        return {}
    out: dict[int, int] = {}
    for row in data.get("pages") or [] if isinstance(data, dict) else []:
        try:
            i, s = int(row["n"]), int(row["score"])
        except (KeyError, TypeError, ValueError):
            continue
        if 1 <= i <= n and 0 <= s <= 3:
            out[i] = s
    return out


def _ask(rt: Any, model: str, text: str, n: int, timeout: float) -> str:
    from workgraph.agents.localmodels.runtime import ModelRuntimeError

    kw: dict[str, Any] = {
        "max_tokens": 30 * n + 40,
        "num_ctx": 8192,
        "timeout": timeout,
    }
    try:
        got = rt.chat(model, SYSTEM, text, fmt=SCHEMA, **kw)
    except ModelRuntimeError as exc:
        if "structured output" not in str(exc):
            raise
        got = rt.chat(
            model,
            SYSTEM + ' Answer JSON only: {"pages": [{"n": 1, "score": 2}]}',
            text,
            **kw,
        )
    return str(got.get("text") or "")


def _title(con: sqlite3.Connection, url: str) -> str:
    p = store.page(con, url)
    if p is None:
        return ""
    try:
        heads = json.loads(p["headings"] or "[]")[:3]
    except ValueError:
        heads = []
    return " | ".join([p["title"] or url, *heads])


def rerank(
    paths: HubPaths,
    host: str,
    goals: list[Goal],
    urls: list[str],
    *,
    rt: Any = None,
    timeout: float = 120,
) -> tuple[int, str]:
    """Move borderline pages' scores by the model's rating; (pages moved,
    why it stopped or "")."""
    from workgraph.agents.localmodels.runtime import ModelRuntimeError
    from workgraph.agents.study.siteindex_goal import version

    if not urls or not goals:
        return 0, ""
    try:
        if rt is None:
            from workgraph.agents.localmodels.backend import make_runtime

            rt = make_runtime(paths)
        from workgraph.agents.study.siteindex_review_model import models

        voters, why = models(rt, paths)
    except (ModelRuntimeError, OSError, ValueError) as exc:
        return 0, f"local model unavailable: {exc}"
    if not voters:
        return 0, why
    model, moved, ver = voters[0], 0, version(goals)
    by = {g.name: g for g in goals}
    with store.connect(paths, host) as con:
        rows = []
        for u in urls:
            r = con.execute(
                "SELECT goal, content, hub, why FROM page_goal WHERE url=? "
                "ORDER BY content DESC LIMIT 1",
                (u,),
            ).fetchone()
            if r and r[0] in by and score.BORDER[0] <= r[1] < score.BORDER[1]:
                rows.append((u, r))
        for i in range(0, len(rows), BATCH):
            batch = rows[i : i + BATCH]
            goal = by[batch[0][1][0]]
            pages = [(u, _title(con, u)) for u, _ in batch]
            try:
                got = parse(
                    _ask(rt, model, prompt(goal, pages), len(pages), timeout),
                    len(pages),
                )
            except (ModelRuntimeError, OSError, ValueError) as exc:
                return moved, f"local model stopped: {exc}"
            for n, rating in got.items():
                u, r = batch[n - 1]
                if u in goal.useful or u in goal.not_useful:
                    continue
                shift = MAX_SHIFT * (rating - 1.5) / 1.5
                reasons = [*json.loads(r[3] or "[]"), f"model {model}: {rating}/3"]
                new = max(0.0, min(1.0, r[1] + shift))
                con.execute(
                    "UPDATE page_goal SET content=?, why=? WHERE url=? AND goal=?",
                    (new, json.dumps(reasons), u, r[0]),
                )
                best = con.execute(
                    "SELECT MAX(content), MAX(hub) FROM page_goal WHERE url=?", (u,)
                ).fetchone()
                store.update_page(
                    con,
                    u,
                    content=best[0],
                    hub=best[1],
                    goal_ver=ver,
                    dormant=int(best[0] < score.RELEVANT and best[1] < score.RELEVANT),
                )
                moved += 1
    return moved, ""
