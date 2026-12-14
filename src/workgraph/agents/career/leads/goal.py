# SPDX-License-Identifier: Apache-2.0
"""Goal fit: is this lead a step toward the job the developer is aiming for?

The AI score says a post is about AI; it cannot tell a senior inference
engineer at a model lab from an "AI trainer" gig on a staffing marketplace.
The goal (``leads.json`` -> ``goal``) names the role families, the levels and
the companies the developer wants. Each lead's **title** is read for:

- a role family (``keywords.toml`` ``[goal.roles]``); none means off-goal;
- another job (``[goal.other_roles]``: front-end, mobile, test, ...) the
  developer listed in ``skip_roles`` (default none), off-goal even when the
  title also says "software engineer";
- its level (``[goal.levels]``); a level the goal does not want is off-goal,
  a title that names no level is kept with fewer points;
- gig work (``[goal.gig]``: AI trainer, data labelling, evaluation gigs;
  ``[goal.gig_text]`` in the post text), off-goal; with ``contracts`` on, a
  gig whose title is code work (``[goal.code_work]``: coding, software
  engineering, a programming language) is an AI contract and kept, so
  AI-company contracts on code pass while non-tech gigs stay out;
- a staffing marketplace (``[goal.staffing]``, title or text), fewer points;
- the company hiring directly (an ATS board source) or one the developer
  listed in ``goal.companies``, more points.

``mode``: ``off`` (default, ranking as before), ``rank`` (goal-fit leads
first) or ``filter`` (off-goal leads are dropped). Patterns are data; no
company is named in the code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from workgraph.agents.career.leads.normalize import Lead

MODES = ("off", "rank", "filter")
LEVELS = ("junior", "mid", "senior", "staff", "principal")
DEFAULT_LEVELS = ["senior", "staff", "principal"]
GOAL_TIER = 0.5  # a role family in the title at a wanted level
POINTS = 30.0  # weight of goal fit in the 0-100 score
_DIRECT = ("greenhouse", "lever", "ashby")
# Work on AI named in a title ("AI Code Evaluator"): with code work, an AI contract.
_AI_WORK = re.compile(r"\b(ai|llm|genai|model|rlhf|agents?)\b", re.I)


@dataclass
class GoalConfig:
    mode: str = "off"
    roles: list[str] = field(default_factory=list)  # empty = every family
    levels: list[str] = field(default_factory=lambda: list(DEFAULT_LEVELS))
    companies: list[str] = field(default_factory=list)  # preferred employers
    contracts: bool = False  # AI contract work on code passes the goal
    skip_roles: list[str] = field(default_factory=list)  # [goal.other_roles]

    @classmethod
    def from_json(cls, raw: Any) -> GoalConfig:
        if not isinstance(raw, dict):
            return cls()
        out = cls(mode=str(raw.get("mode", "off")).strip().lower() or "off")
        for key in ("roles", "levels", "companies", "skip_roles"):
            value = raw.get(key)
            if isinstance(value, list):
                items = [str(v).strip() for v in value if str(v).strip()]
                if key != "companies":
                    items = [v.lower() for v in items]
                setattr(out, key, items)
        out.contracts = bool(raw.get("contracts", False))
        return out

    def to_json(self) -> dict[str, Any]:
        return {"mode": self.mode, "roles": self.roles, "levels": self.levels,
                "companies": self.companies, "contracts": self.contracts,
                "skip_roles": self.skip_roles}  # fmt: skip

    def validate(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"goal mode {self.mode!r}: one of {', '.join(MODES)}")
        known = families()
        bad = [r for r in self.roles if r not in known]
        if bad:
            raise ValueError(f"goal roles {bad}: use {', '.join(known)}")
        other = other_families()
        bad = [r for r in self.skip_roles if r not in other]
        if bad:
            raise ValueError(f"goal skip roles {bad}: use {', '.join(other)}")
        bad = [lv for lv in self.levels if lv not in LEVELS]
        if bad:
            raise ValueError(f"goal levels {bad}: use {', '.join(LEVELS)}")

    @property
    def on(self) -> bool:
        return self.mode != "off"


@cache
def _data() -> dict[str, Any]:
    from workgraph.agents.career.leads.rank import words

    goal = words().get("goal") or {}
    return goal if isinstance(goal, dict) else {}


def families() -> list[str]:
    return list((_data().get("roles") or {}).keys())


def other_families() -> list[str]:
    return list((_data().get("other_roles") or {}).keys())


def skipped_role(title: str, skip: list[str]) -> str:
    """The first ``[goal.other_roles]`` family in ``skip`` the title names."""
    table = _data().get("other_roles") or {}
    return next(
        (n for n in skip if n in table and re.search(table[n], title, re.I)), ""
    )


def _first(table: str, text: str) -> tuple[str, str]:
    """(name, matched text) of the first pattern in ``[goal.<table>]`` that hits."""
    for name, rx in (_data().get(table) or {}).items():
        m = re.search(rx, text, re.I)
        if m:
            return name, m.group(0).strip()
    return "", ""


def roles_of(title: str, wanted: list[str]) -> list[str]:
    table = _data().get("roles") or {}
    return [
        name
        for name, rx in table.items()
        if (not wanted or name in wanted) and re.search(rx, title, re.I)
    ]


def level_of(title: str) -> str:
    """The title's level, most senior first; '' when the title names none."""
    return _first("levels", title)[0]


def _direct(lead: Lead) -> bool:
    return lead.source.partition(":")[0] in _DIRECT


def _preferred(lead: Lead, companies: list[str]) -> bool:
    co = lead.company.strip().lower()
    return bool(co) and any(c.strip().lower() == co for c in companies)


def fit(lead: Lead, goal: GoalConfig) -> tuple[float, str]:
    """(0-1 fit, plain reason). 0 with an ``off-goal`` reason when it does not fit."""
    title = lead.title
    other = skipped_role(title, goal.skip_roles)
    if other:
        return 0.0, f"off-goal: {other.replace('-', ' ')} role"
    gig, hit = _first("gig", title)
    if not gig:
        gig, hit = _first("gig_text", lead.text[:3000])
    roles = roles_of(title, goal.roles)
    if goal.contracts and (gig or not roles):
        code, _ = _first("code_work", title)
        ai = _AI_WORK.search(title)
        ai_company = "ai-company" in lead.tags  # sources.AI_COMPANY
        if code and (gig or ai or ai_company):
            why = hit or (ai.group(0) if ai else "AI company")
            return _contract_fit(lead, goal, why)
    if gig:
        return 0.0, f"off-goal: gig work ({hit[:40]})"
    if not roles:
        return 0.0, "off-goal: role not in your goal"
    level = level_of(title)
    if level and level not in goal.levels:
        return 0.0, f"off-goal: {level} level"
    score = 0.5 + (0.3 if level else 0.1)
    bits = [
        ", ".join(r.replace("-", " ") for r in roles[:2]),
        level or "level not posted",
    ]
    staffing, _ = _first("staffing", f"{title}\n{lead.text[:3000]}")
    if staffing:
        score -= 0.2
        bits.append("staffing marketplace")
    elif _direct(lead):
        score += 0.1
        bits.append("hiring directly")
    if _preferred(lead, goal.companies):
        score += 0.1
        bits.append("a company you named")
    return round(max(0.0, min(1.0, score)), 2), "goal: " + ", ".join(bits)


def _contract_fit(lead: Lead, goal: GoalConfig, hit: str) -> tuple[float, str]:
    """An AI contract on code: on the goal below a role at a wanted level."""
    level = level_of(lead.title)
    if level and level not in goal.levels:
        return 0.0, f"off-goal: {level} level"
    score = 0.4 + (0.1 if level else 0.0)
    bits = [f"AI contract on code ({hit[:30]})", level or "level not posted"]
    if _preferred(lead, goal.companies):
        score += 0.1
        bits.append("a company you named")
    return round(score, 2), "goal: " + ", ".join(bits)


def apply(lead: Lead, goal: GoalConfig) -> str:
    """Fill ``lead.goal``/``goal_why``; return the drop reason in filter mode."""
    if not goal.on:
        return ""
    lead.goal, lead.goal_why = fit(lead, goal)
    if goal.mode == "filter" and lead.goal_why.startswith("off-goal"):
        return "goal: " + lead.goal_why.removeprefix("off-goal: ")
    return ""
