# SPDX-License-Identifier: Apache-2.0
"""Quality metrics of the career features (H2, read by ``agents improve``).

Data metrics read the career files with no model; ``mock_golden`` runs the
two mock judges on the fixed transcripts in ``golden.toml`` (needs models).
Each returns ``{name: value}``; ``None`` = no data yet.
"""

from __future__ import annotations

import re
import statistics
import tomllib
from typing import Any

from workgraph.agents.career import brag, debrief, mock


def brag_metrics(ctx: Any) -> dict[str, float | None]:
    """confirmed_share: drafts the developer kept (of those decided);
    unsourced_share: confirmed entries still holding a number no evidence has."""
    rows = brag.load(ctx.paths)["entries"]
    decided = [
        e
        for e in rows
        if e.get("origin") != "manual" and e.get("status") in ("confirmed", "dropped")
    ]
    confirmed = [e for e in rows if e.get("status") == "confirmed"]
    return {
        "confirmed_share": (
            sum(1 for e in decided if e["status"] == "confirmed") / len(decided)
            if decided
            else None
        ),
        "unsourced_share": (
            sum(1 for e in confirmed if e.get("unsourced")) / len(confirmed)
            if confirmed
            else None
        ),
    }


def debrief_metrics(ctx: Any) -> dict[str, float | None]:
    """bank_leaks: bank questions that still name a company from a debrief
    (must stay 0); model_generalised_share: questions a model rewrote."""
    companies = {str(r.get("company") or "") for r in debrief.debriefs(ctx.paths)}
    qs = debrief.load_bank(ctx.paths)["questions"]
    if not qs:
        return {"bank_leaks": None, "model_generalised_share": None}
    leaks = 0
    for q in qs:
        text = str(q.get("q") or "")
        if any(c and re.search(rf"(?i)\b{re.escape(c)}\b", text) for c in companies):
            leaks += 1
    model = sum(1 for q in qs if str(q.get("generalised", "")).startswith("model:"))
    return {"bank_leaks": float(leaks), "model_generalised_share": model / len(qs)}


def mock_metrics(ctx: Any) -> dict[str, float | None]:
    """Over the last 20 real mocks: judge agreement and the disputed share."""
    rows = [r for r in mock.history(ctx.paths) if r.get("agreement") is not None][-20:]
    if not rows:
        return {"judge_agreement": None, "disputed_share": None}
    lines = [ln for r in rows for ln in r.get("lines") or []]
    judged = [ln for ln in lines if ln.get("status") in ("agreed", "disputed")]
    return {
        "judge_agreement": statistics.mean(float(r["agreement"]) for r in rows),
        "disputed_share": (
            sum(1 for ln in judged if ln["status"] == "disputed") / len(judged)
            if judged
            else None
        ),
    }


def mock_golden(ctx: Any) -> dict[str, float | None]:
    """Run both judges on fixed transcripts with a known score band.

    golden_agreement: share of rubric lines the two judges agree on;
    golden_in_band: share of cases whose agreed overall falls in its band.
    """
    if ctx.golden is None or not ctx.golden.is_file() or ctx.load_models is None:
        return {"golden_agreement": None, "golden_in_band": None}
    cases = tomllib.loads(ctx.golden.read_text(encoding="utf-8")).get("case") or []
    chat, installed = ctx.load_models()
    from workgraph.agents.hub import career_config as cfgmod

    cfg = cfgmod.load(ctx.paths)
    names = mock.judges_for(installed, cfg.models.get("writer", ""), cfg.models)
    if len(names) < 2:
        return {"golden_agreement": None, "golden_in_band": None}
    ctx.used_models.extend(names)
    agreed = judged = in_band = 0
    for case in cases:
        rubric = mock.load_rubric(None, str(case["kind"]))
        s = mock.Session(
            str(case["kind"]),
            str(case.get("level") or "senior"),
            "",
            mock.Question(str(case["turns"][0]["text"]), "golden"),
            0,
            [{"who": t["who"], "text": t["text"]} for t in case["turns"]],
        )
        lines, _, _ = mock.grade(rubric, s, [(chat, n) for n in names])
        summ = mock.summary(lines)
        agreed += sum(1 for ln in lines if ln["status"] == "agreed")
        judged += sum(1 for ln in lines if ln["status"] in ("agreed", "disputed"))
        lo, hi = case["band"]
        if summ["overall"] is not None and lo <= summ["overall"] <= hi:
            in_band += 1
    return {
        "golden_agreement": agreed / judged if judged else None,
        "golden_in_band": in_band / len(cases) if cases else None,
    }


def leads_metrics(ctx: Any) -> dict[str, float | None]:
    """Job leads (ADR-0083), from the latest run and the last 30 days of votes:
    hours_reasoned_share: new leads whose hours verdict is async/fit/partial
    (a quoted reason, not "unknown"); down_vote_share: votes that were down;
    dead_link_share: new leads dropped as dead; source_error_share."""
    from workgraph.agents.career.leads import runner
    from workgraph.agents.career.store import read_rows

    data = runner.load_day(ctx.paths)
    out: dict[str, float | None] = {
        "hours_reasoned_share": None,
        "down_vote_share": None,
        "dead_link_share": None,
        "source_error_share": None,
    }
    if data:
        new = set(data.get("new_ids") or [])
        rows = [r for r in data.get("leads") or [] if r.get("id") in new]
        if rows:
            ok = sum(1 for r in rows if r.get("night") in ("async", "fit", "partial"))
            out["hours_reasoned_share"] = ok / len(rows)
            out["dead_link_share"] = float(data.get("dead") or 0) / (
                len(rows) + float(data.get("dead") or 0)
            )
        status = data.get("status") or {}
        if status:
            bad = sum(1 for v in status.values() if str(v).startswith("error"))
            out["source_error_share"] = bad / len(status)
    votes = read_rows(runner.votes_path(ctx.paths))[-200:]
    if votes:
        out["down_vote_share"] = sum(
            1 for v in votes if int(v.get("vote") or 0) < 0
        ) / len(votes)
    return out
