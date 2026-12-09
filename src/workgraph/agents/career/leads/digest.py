# SPDX-License-Identifier: Apache-2.0
"""The day's list as Markdown and one notification line.

Every lead links the job board's own URL and names it ("via Remotive"), as
the public APIs ask. The browser view is the served board (``board.py``).
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.career.leads.config import LeadsConfig
from workgraph.agents.career.leads.goal import GOAL_TIER
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.leads.rank import AI_TIER

NIGHT_LABEL = {
    "async": "async",
    "fit": "in your hours",
    "partial": "partly in your hours",
    "unknown": "hours not posted",
}


def is_ai(lead: Lead) -> bool:
    return lead.ai >= AI_TIER


def is_goal(lead: Lead) -> bool:
    return lead.goal >= GOAL_TIER


def line(lead: Lead) -> str:
    bits = [NIGHT_LABEL.get(lead.night, lead.night)]
    if lead.engagement:
        bits.append("/".join(lead.engagement))
    if lead.pay:
        bits.append(lead.pay)
    elif lead.pay_hourly:
        bits.append(f"~${lead.pay_hourly:g}/h")
    return " · ".join(bits)


def markdown(
    day: str, cfg: LeadsConfig, leads: list[Lead], data: dict[str, Any]
) -> str:
    ai = sum(1 for x in leads if is_ai(x))
    out = [
        f"# Job leads {day}",
        "",
        f"Your window {cfg.window} ({cfg.zone_name()}), types {', '.join(cfg.types)}. "
        f"{len(leads)} new, {ai} AI. Fetched {data.get('fetched', 0)}, "
        f"{data.get('unique', 0)} unique, {len(data.get('leads') or [])} kept.",
        "",
    ]
    if cfg.goal.on:
        fits = sum(1 for x in leads if is_goal(x))
        out[-1:] = [
            f"Goal ({cfg.goal.mode}): {fits} of {len(leads)} fit your goal.",
            "",
        ]
    if not leads:
        out.append("No new leads today.")
    for i, x in enumerate(leads, 1):
        tag = (" **GOAL**" if is_goal(x) else "") + (" **AI**" if is_ai(x) else "")
        out += [
            f"{i}. [{x.title}]({x.url}) — {x.company}{tag}  ",
            f"   {line(x)} · score {x.score:g} · via {x.label} · `{x.id}`  ",
            f"   why: {'; '.join(x.reasons) or 'matches your filters'}",
        ]
    dropped = data.get("dropped") or {}
    if dropped:
        out += [
            "",
            "Dropped: "
            + ", ".join(
                f"{k} {v}" for k, v in sorted(dropped.items(), key=lambda kv: -kv[1])
            ),
        ]
    errors = {
        k: v
        for k, v in (data.get("status") or {}).items()
        if str(v).startswith("error")
    }
    if errors:
        out += [
            "",
            "Sources with errors: "
            + "; ".join(f"{k} ({v[7:80]})" for k, v in errors.items()),
        ]
    out += [
        "",
        "Next: `workgraph agents career leads promote <id>` · "
        "`leads vote <id> up|down` · `leads open`",
    ]
    return "\n".join(out) + "\n"


def notification(leads: list[Lead]) -> tuple[str, str] | None:
    if not leads:
        return None
    ai = sum(1 for x in leads if is_ai(x))
    top = leads[0]
    return (
        f"Job leads: {len(leads)} new ({ai} AI)",
        f"Top: {top.title} — {top.company} ({NIGHT_LABEL.get(top.night, top.night)})",
    )
