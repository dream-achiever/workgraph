# SPDX-License-Identifier: Apache-2.0
"""What a complete answer must cover, and whether it does (ADR-0077 §19, C2).

An answer can be free of errors and still leave out the point an interviewer
waits for. Every reviewer lists the points a complete answer must cover
(``must_cover`` in its review, so no extra call), whether or not the answer
covers them. The judge then, in one call, keeps the points a strong answer
really needs (at most ``MAX_POINTS``) and scores each one: covered, partly or
missing. On later revisions the same points are scored again (``fixed``), so
coverage compares like with like.

Missing points go to the revision as their own list, separate from errors;
an answer that still misses one is ``incomplete``, never ``verified``.
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.study.llm import MODEL_ERRORS, Chat, Log, _json_call

MAX_POINTS = 8
COVER = ("yes", "partly", "no")

COVERAGE = """Question: {q}
Answer:
<<<
{answer}
>>>
Points a complete interview answer may need to cover:
{points}

For each point decide:
- "needed": true only if a strong candidate must make this point to answer THIS
  question well (false for nice-to-have, off-topic, duplicate or wrong points);
- "covered": "yes" if the answer makes the point correctly, "partly" if it
  only hints at it, "no" if it is missing.
{fixed}Reply with one JSON object and nothing else:
{{"points": [{{"n": 1, "needed": true or false, "covered": "yes|partly|no"}}]}}
"""

FIXED = "All points below were already agreed as needed: set needed to true.\n"

COVERAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "points": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "needed": {"type": "boolean"},
                    "covered": {"type": "string", "enum": list(COVER)},
                },
                "required": ["n", "needed", "covered"],
            },
        }
    },
    "required": ["points"],
}


def candidates(verdicts: list[dict[str, Any]], limit: int = 12) -> list[str]:
    """Merged ``must_cover`` points of every reviewer, each wording once."""
    out: list[str] = []
    seen: set[str] = set()
    for v in verdicts:
        for p in v.get("must_cover") or []:
            text = " ".join(str(p).split())
            key = text.lower().rstrip(".")
            if len(text.split()) >= 2 and key not in seen:
                seen.add(key)
                out.append(text)
    return out[:limit]


def score(
    chat: Chat,
    model: str,
    q: str,
    body: str,
    points: list[str],
    log: Log,
    fixed: bool = False,
) -> dict[str, Any] | None:
    """``{"points", "missing", "partly"}``; None when the judge did not answer.

    ``fixed``: ``points`` are the agreed checklist (every one needed).
    """
    if not points:
        return None
    try:
        data = _json_call(
            chat,
            model,
            "You are a strict, fair interview bar-raiser.",
            COVERAGE.format(
                q=q,
                answer=body,
                points="\n".join(f"{n}. {p}" for n, p in enumerate(points, 1)),
                fixed=FIXED if fixed else "",
            ),
            max(600, 120 + 60 * len(points)),
            COVERAGE_SCHEMA,
        )
    except MODEL_ERRORS as exc:
        log(f"  coverage check skipped: {exc}")
        return None
    rows = data.get("points")
    if not isinstance(rows, list):
        log("  coverage check skipped: no points in the reply")
        return None
    by_n: dict[int, dict[str, Any]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            n = int(str(r.get("n")))
        except (TypeError, ValueError):
            continue
        if 1 <= n <= len(points):
            by_n.setdefault(n, r)
    if not by_n:
        log("  coverage check skipped: no usable verdicts")
        return None
    kept: list[str] = []
    missing: list[str] = []
    partly: list[str] = []
    for n, p in enumerate(points, 1):
        r = by_n.get(n)
        if r is None:
            if fixed:  # an agreed point the judge skipped: not shown as covered
                kept.append(p)
                partly.append(p)
            continue
        if not fixed and r.get("needed") is not True:
            continue
        kept.append(p)
        cov = str(r.get("covered") or "").lower()
        if cov == "no":
            missing.append(p)
        elif cov != "yes":
            partly.append(p)
    kept, missing, partly = kept[:MAX_POINTS], missing, partly
    return {
        "points": kept,
        "missing": [m for m in missing if m in kept],
        "partly": [p for p in partly if p in kept],
    }


def share(c: dict[str, Any] | None) -> float | None:
    """0..1 coverage: a partly covered point counts half."""
    if not c or not c.get("points"):
        return None
    total = len(c["points"])
    lost = len(c.get("missing") or []) + 0.5 * len(c.get("partly") or [])
    return round(max(0.0, (total - lost) / total), 3)
