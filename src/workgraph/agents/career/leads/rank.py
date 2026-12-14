# SPDX-License-Identifier: Apache-2.0
"""AI-first score with plain reasons, engagement type, filters and feedback.

Score (0-100): AI 40, night fit 25, engagement 15, skills 15, freshness 5,
plus the developer's votes (``feedback``) and, when a goal is on, goal fit
30 (``goal.py``). Each part adds a reason, so the
digest says why a lead is where it is.
"""

from __future__ import annotations

import datetime as dt
import re
import tomllib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files
from typing import Any

from workgraph.agents.career.leads import goal as goalmod
from workgraph.agents.career.leads import pay as paymod
from workgraph.agents.career.leads import resumes
from workgraph.agents.career.leads.config import LeadsConfig
from workgraph.agents.career.leads.normalize import Lead

AI_TIER = 0.45  # needs an AI word in the title; these leads always rank first
# a company's own job board (source name '<kind>:<board>'): it lists open roles only
COMPANY_BOARD_KINDS = ("greenhouse", "lever", "ashby")
NIGHT_POINTS = {"async": 25.0, "fit": 25.0, "partial": 10.0, "unknown": 8.0, "no": 0.0}


@cache
def words() -> dict[str, Any]:
    text = (
        files("workgraph.agents.career.leads")
        .joinpath("keywords.toml")
        .read_text("utf-8")
    )
    return tomllib.loads(text)


def ai_score(lead: Lead, extra: Sequence[str] = ()) -> tuple[float, list[str]]:
    """0-1: the title counts most (0.6 for one strong AI word), the body adds at
    most 0.4, so a post that only lists AI roles elsewhere ranks low."""
    title = lead.title.lower()
    body = f"{' '.join(lead.tags)} {lead.text[:6000]}".lower()
    t_sum = b_sum = 0.0
    hits: list[str] = []
    for pattern, weight in words()["ai"].items():
        rx = re.compile(pattern, re.I)
        t = rx.search(title)
        b = None if t else rx.search(body)
        if t:
            t_sum += float(weight)
        elif b:
            b_sum += float(weight)
        if t or b:
            hits.append((t or b).group(0).strip())  # type: ignore[union-attr]
    for w in extra:
        rx = re.compile(rf"\b{re.escape(w.lower())}\b")
        if w and rx.search(title):
            t_sum += 0.3
            hits.append(w)
        elif w and rx.search(body):
            b_sum += 0.3
            hits.append(w)
    score = 0.6 * min(1.0, t_sum / 0.5) + 0.4 * min(1.0, b_sum / 1.5)
    return round(min(1.0, score), 3), hits


def engagement(lead: Lead) -> list[str]:
    """Posted types first; otherwise words in the title and the start of the text."""
    if lead.types:
        return sorted(set(lead.types))
    text = f"{lead.title} {lead.location} {lead.pay} {lead.text[:3000]}"
    return [k for k, rx in words()["engagement"].items() if re.search(rx, text, re.I)]


def skill_hits(lead: Lead, skills: list[str]) -> list[str]:
    text = f"{lead.title} {' '.join(lead.tags)} {lead.text[:6000]}".lower()
    out = []
    for s in skills:
        rx = s if any(c in s for c in "\\|()[]?+*") else rf"\b{re.escape(s.lower())}\b"
        try:
            if re.search(rx, text, re.I):
                out.append(resumes.label(s))
        except re.error:
            continue
    return out


_RATE = re.compile(
    r"(?i)(?:usd|\$)\s*(\d{1,4}(?:\.\d+)?)\s*(?:-|\u2013|to)?\s*"
    r"(?:\$?\s*(\d{1,4}(?:\.\d+)?))?\s*(?:/|per|an?)\s*(?:hr|hour)"
)
_ANNUAL = re.compile(r"(?i)(?:usd|\$)\s*(\d{2,3})(?:,(\d{3})|k)\b")


def hourly_usd(pay: str, text: str = "") -> float | None:
    """Top posted USD hourly rate, or annual/2000; None when no USD rate is posted."""
    for src in (pay, text[:4000]):
        m = _RATE.search(src)
        if m:
            return float(m.group(2) or m.group(1))
    m = _ANNUAL.search(pay)
    if m:
        annual = int(m.group(1)) * 1000 + (int(m.group(2)) if m.group(2) else 0)
        return round(annual / 2000, 1)
    return None


# ------------------------------------------------------------------ feedback


@dataclass
class Feedback:
    """Votes: rejected jobs, title-word weights and muted companies.

    "Not for me" is about one job, never its company: a down vote hides that
    job and lowers similar titles, but other jobs at the company still show.
    A company is muted only by a down vote row with ``"scope": "company"``
    (2+ such downs, no up vote and no application to it)."""

    muted: set[str] = field(default_factory=set)
    weights: dict[str, float] = field(default_factory=dict)
    rejected: set[str] = field(default_factory=set)  # job ids voted down

    @classmethod
    def from_votes(cls, votes: list[dict[str, Any]]) -> Feedback:
        ups, downs = Counter[str](), Counter[str]()
        w: Counter[str] = Counter()
        rejected: set[str] = set()
        liked: set[str] = set()
        for v in votes:
            company = str(v.get("company") or "").strip().lower()
            vote = 1 if int(v.get("vote") or 0) > 0 else -1
            if vote > 0:
                ups[company] += 1
                liked.add(str(v.get("id") or ""))
            elif v.get("scope") == "company":
                downs[company] += 1
            elif v.get("id"):
                rejected.add(str(v["id"]))
            for word in set(_title_words(str(v.get("title") or ""))):
                w[word] += vote
        muted = {c for c, n in downs.items() if c and n >= 2 and not ups[c]}
        weights = {k: max(-6.0, min(6.0, 2.0 * n)) for k, n in w.items() if n}
        return cls(muted, weights, rejected - liked)

    def adjust(self, lead: Lead) -> float:
        return sum(self.weights.get(t, 0.0) for t in set(_title_words(lead.title)))


_STOP = {
    "senior",
    "junior",
    "lead",
    "staff",
    "remote",
    "the",
    "and",
    "for",
    "with",
    "engineer",
    "developer",
    "of",
    "a",
    "-",
}


def _title_words(title: str) -> list[str]:
    return [
        t for t in re.findall(r"[a-z][a-z0-9+#.]{1,}", title.lower()) if t not in _STOP
    ]


# --------------------------------------------------------------------- score


def order(lead: Lead, cfg: LeadsConfig | None = None) -> tuple[Any, ...]:
    """Sort key: goal fit first (all 0 when the goal is off), then the AI
    tier (the developer's priority), then score. With ``sort = "pay"``, roles
    the developer can be hired for (goal fit above 0; every lead when the
    goal is off) come first, best posted pay first, then leads without pay."""
    if cfg is not None and cfg.sort == "pay":
        can_do = lead.goal > 0 or not cfg.goal.on
        return (
            0 if can_do else 1,
            0 if lead.pay_hourly else 1,
            -lead.pay_hourly,
            *order(lead),
        )
    return (
        0 if lead.goal >= goalmod.GOAL_TIER else 1,
        -lead.goal,
        0 if lead.ai >= AI_TIER else 1,
        -lead.score,
        lead.id,
    )


def _excluded(lead: Lead, cfg: LeadsConfig) -> str:
    text = f"{lead.title} {lead.company} {lead.text[:4000]}".lower()
    for w in cfg.exclude:
        if w and re.search(rf"\b{re.escape(w.lower())}\b", text):
            return f"excluded word: {w}"
    return other_language(lead.title, cfg.languages)


def other_language(title: str, spoken: list[str]) -> str:
    """'language: german' when the title asks for a language not in
    ``spoken`` ("Fluent in German", "Spanish speakers", "Hindi-speaking",
    "native Japanese"); '' when ``spoken`` is empty or none is asked."""
    if not spoken:
        return ""
    names = "|".join(
        re.escape(n) for n in words().get("languages", {}).get("names", [])
    )
    if not names:
        return ""
    lang = rf"\b(?:{names})\b"
    joined = rf"{lang}(?:\s*(?:,|/|&|\band\b|\bor\b)\s*{lang})*"  # English and German
    rx = (
        rf"\b(?:fluent|fluency|proficien\w*|native)\s+(?:in\s+)?({joined})"
        rf"|({joined})[- ](?:speak(?:ers?|ing)|fluent|native)\b"
    )
    have = {s.strip().lower() for s in spoken}
    for m in re.finditer(rx, title, re.I):
        for name in re.findall(lang, m.group(1) or m.group(2), re.I):
            if name.lower() not in have:
                return f"language: {name.lower()}"
    return ""


def off_now(lead: Lead, cfg: LeadsConfig, where: str = "") -> str:
    """Why a lead kept on an earlier day fails today's rules, or ''.

    Rules only (no fetch, no model): excluded words, the goal and the
    location rules as set now, reading ``where``, the location the
    employer's own board gives the job, before the job board's (a job board
    may say "anywhere" for a role the employer limits to one country).
    Earlier leads get no new expensive work; these are free."""
    from dataclasses import replace

    from workgraph.agents.career.leads import nightfit

    why = _excluded(lead, cfg) or goalmod.apply(replace(lead), cfg.goal)
    if why:
        return why
    if where.strip() and where.strip() != lead.location.strip():
        ok, place = nightfit.eligibility(replace(lead, location=where), cfg)
        return "" if ok else f"employer's board: {place}"
    ok, place = nightfit.eligibility(lead, cfg)  # the location rules as they are now
    return "" if ok else place


def drop_reason(lead: Lead, cfg: LeadsConfig, fb: Feedback, today: dt.date) -> str:
    """Why the lead is filtered out, or '' to keep it."""
    if not lead.eligible:
        return lead.eligible_why or "location"
    if lead.night == "no":
        return "hours: " + lead.night_why
    if lead.engagement and not set(lead.engagement) & set(cfg.types):
        return "type: " + "/".join(lead.engagement)
    if not lead.engagement and not cfg.keep_unknown_type:
        return "type not posted"
    why = _excluded(lead, cfg)
    if why:
        return why
    if lead.id in fb.rejected:
        return "not for me"
    if lead.company.strip().lower() in fb.muted:
        return "muted company"
    why = goalmod.apply(lead, cfg.goal)
    if why:
        return why
    on_board = lead.source.partition(":")[0] in COMPANY_BOARD_KINDS
    if lead.posted and not (cfg.company_boards_any_age and on_board):
        try:
            age = (today - dt.date.fromisoformat(lead.posted)).days
        except ValueError:
            age = 0
        if age > cfg.max_age_days:
            return f"older than {cfg.max_age_days} days"
    if cfg.min_hourly_usd:
        rate = hourly_usd(lead.pay, lead.text)
        if rate is not None and rate < cfg.min_hourly_usd:
            return f"pay ${rate:g}/h below ${cfg.min_hourly_usd:g}/h"
    return ""


def score(
    lead: Lead, cfg: LeadsConfig, fb: Feedback, today: dt.date, ai_board: bool = False
) -> Lead:
    reasons: list[str] = []
    ai, hits = ai_score(lead, cfg.include)
    lead.ai = round(ai, 2)
    if hits:
        reasons.append("AI: " + ", ".join(dict.fromkeys(hits[:4])))
        if ai_board:
            ai = min(1.0, ai + 0.1)
    night = NIGHT_POINTS.get(lead.night, 0.0)
    if lead.night in ("async", "fit", "partial"):
        reasons.append(lead.night_why)
    eng = 0.0
    wanted = set(lead.engagement) & set(cfg.types)
    if wanted:
        eng = 15.0
        reasons.append("/".join(sorted(wanted)))
    elif not lead.engagement:
        eng = 5.0
    lead.skills_hit = skill_hits(lead, cfg.skills)
    skills = 15.0 * min(1.0, len(lead.skills_hit) / 4) if cfg.skills else 0.0
    if lead.skills_hit:
        reasons.append("skills: " + ", ".join(lead.skills_hit[:5]))
    fresh = 0.0
    if lead.posted:
        try:
            age = max(0, (today - dt.date.fromisoformat(lead.posted)).days)
            fresh = 5.0 * max(0.0, 1 - age / max(1, cfg.max_age_days))
        except ValueError:
            pass
    goal_pts = 0.0
    if cfg.goal.on:
        lead.goal, lead.goal_why = goalmod.fit(lead, cfg.goal)
        goal_pts = goalmod.POINTS * lead.goal
        reasons.insert(0, lead.goal_why)
    if paymod.apply(lead) and cfg.sort == "pay":
        reasons.insert(0, f"pay ~${lead.pay_hourly:g}/h")
    bonus = fb.adjust(lead)
    if bonus:
        reasons.append(f"your votes {bonus:+g}")
    lead.score = round(40 * ai + night + eng + skills + fresh + goal_pts + bonus, 1)
    lead.reasons = reasons
    return lead
