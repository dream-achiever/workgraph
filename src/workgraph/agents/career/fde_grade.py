# SPDX-License-Identifier: Apache-2.0
"""Grading and history for the FDE customer simulator (ADR-0093 §8).

Two parts. The deterministic part needs no model and is the same every time:

- requirements coverage = hidden requirements uncovered / total,
- data coverage = planted data issues named in the findings / total (an
  issue counts when any of its keywords appears in the findings text,
  whole word, case-insensitive; see ``fde_data``),
- time factor = 1 inside the limit, else ``1 - over / limit`` (floor 0),
- ``score`` = 10 x (``W_REQ`` x requirements + ``W_DATA`` x data +
  ``W_TIME`` x time), one decimal.

The model part (when a local model is available) is the cross-family judge
of ``mock.grade`` on four lines (discovery, communication, trade-offs,
scoping) with the coverage numbers given as facts. Each session is a row in
``~/.agents/career/fde_sims.jsonl``.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.career import fde_data, mock, store
from workgraph.agents.career.fde_sim import Result, Scenario, mentions
from workgraph.agents.context import HubPaths

W_REQ = 0.5
W_DATA = 0.4
W_TIME = 0.1


def sims_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "fde_sims.jsonl"


def found_issues(text: str, issues: list[fde_data.Issue]) -> list[str]:
    return [i.id for i in issues if any(mentions(text, k) for k in i.keywords)]


def coverage(
    sc: Scenario, issues: list[fde_data.Issue], res: Result, limit: int
) -> dict[str, Any]:
    """The deterministic grade (see module docstring)."""
    text = "\n".join(res.findings.values())
    found = found_issues(text, issues)
    req = len(res.revealed) / len(sc.hidden) if sc.hidden else 1.0
    data = len(found) / len(issues) if issues else 1.0
    over = max(0.0, res.minutes_used - limit)
    time_f = 1.0 if over == 0 else max(0.0, 1 - over / limit) if limit else 0.0
    return {
        "requirements": {
            "found": len(res.revealed),
            "total": len(sc.hidden),
            "ids": list(res.revealed),
            "missed": [r.id for r in sc.hidden if r.id not in res.revealed],
        },
        "data_issues": {
            "found": len(found),
            "total": len(issues),
            "ids": found,
            "missed": [i.id for i in issues if i.id not in found],
        },
        "minutes": res.minutes_used,
        "limit": limit,
        "in_time": over == 0,
        "score": round(10 * (W_REQ * req + W_DATA * data + W_TIME * time_f), 1),
    }


def facts(cov: dict[str, Any], issues: list[fde_data.Issue]) -> str:
    what = {i.id: i.what for i in issues}
    r, d = cov["requirements"], cov["data_issues"]
    lines = [
        "Simulator coverage (deterministic, ADR-0093 §8):",
        f"- hidden requirements uncovered: {r['found']}/{r['total']}"
        + (f"; missed: {', '.join(r['missed'])}" if r["missed"] else ""),
        f"- planted data issues named: {d['found']}/{d['total']}",
    ]
    lines += [f"  - missed: {what.get(x, x)}" for x in d["missed"]]
    lines.append(f"- time: {cov['minutes']} of {cov['limit']} min")
    return "\n".join(lines)


def transcript(res: Result) -> list[dict[str, str]]:
    """Mock-shaped turns: customer lines as interviewer, findings last."""
    turns = [
        {
            "who": "candidate" if t["who"] == "engineer" else "interviewer",
            "text": t["text"],
        }
        for t in res.turns
    ]
    found = "\n\n".join(f"{k.upper()}:\n{v}" for k, v in res.findings.items() if v)
    if found:
        turns.append({"who": "candidate", "text": f"Findings at the end:\n{found}"})
    return turns


def model_grade(
    rubric: mock.Rubric,
    sc: Scenario,
    res: Result,
    level: str,
    judges: list[mock.Model],
    fact_text: str,
) -> dict[str, Any] | None:
    """Judge lines and summary, or None when no judge answered."""
    q = mock.Question(sc.ask, f"fde-sim:{sc.id}")
    s = mock.Session("fde", level, "forward-deployed", q, 0, transcript(res))
    lines, verdicts, errors = mock.grade(rubric, s, judges, fact_text)
    if not verdicts:
        return {"errors": errors} if errors else None
    return {
        "judges": [v["model"] for v in verdicts],
        "lines": lines,
        "strong": [x for v in verdicts for x in v["strong"]][:6],
        "fix": [x for v in verdicts for x in v["fix"]][:6],
        "errors": errors,
        **mock.summary(lines),
    }


def row(
    sc: Scenario,
    meta: dict[str, Any],
    folder: Path,
    res: Result,
    cov: dict[str, Any],
    graded: dict[str, Any] | None,
    now: dt.datetime,
) -> dict[str, Any]:
    stamp = store.now_iso(now)
    return {
        "id": store.short_id(sc.id, str(meta.get("started")), stamp),
        "at": stamp,
        "scenario": sc.id,
        "seed": meta.get("seed"),
        "folder": str(folder),
        "stopped": res.stopped,
        "turns": res.turns,
        "findings": res.findings,
        "coverage": cov,
        "score": cov["score"],
        "model": (graded or {}).get("overall"),
        "lines": (graded or {}).get("lines") or [],
        "fix": (graded or {}).get("fix") or [],
        "judges": (graded or {}).get("judges") or [],
    }


def save(paths: HubPaths, r: dict[str, Any]) -> None:
    store.append_row(sims_path(paths), r)


def history(paths: HubPaths, sid: str | None = None) -> list[dict[str, Any]]:
    return [
        r for r in store.read_rows(sims_path(paths)) if sid in (None, r.get("scenario"))
    ]


def report(cov: dict[str, Any], issues: list[fde_data.Issue]) -> list[str]:
    what = {i.id: i.what for i in issues}
    r, d = cov["requirements"], cov["data_issues"]
    out = [
        f"Requirements uncovered: {r['found']}/{r['total']}",
        *(f"  missed: {x}" for x in r["missed"]),
        f"Data issues named:      {d['found']}/{d['total']}",
        *(f"  missed: {what.get(x, x)}" for x in d["missed"]),
        f"Time: {cov['minutes']:g} of {cov['limit']} min"
        + ("" if cov["in_time"] else " (over)"),
        f"Coverage score: {cov['score']:g}/10",
    ]
    return out
