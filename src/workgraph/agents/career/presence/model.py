# SPDX-License-Identifier: Apache-2.0
"""One public profile from LinkedIn, the career profile, settings and repos.

Precedence: presence settings > LinkedIn export > ``career profile`` facts.
Brag entries appear only when their id is in ``highlights`` and always pass
through ``stories.sanitise`` with the career ``private_terms`` first.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

_SENTENCE = re.compile(r"(?<=[.!?])\s+")
PITCH_MAX = 320
RECENT_DAYS = 180
IMPACT_MAX = 6
FOCUS_JOBS = 2  # the README is about the current job, then the last one


@dataclass
class Profile:
    name: str = ""
    headline: str = ""
    pitch: str = ""
    location: str = ""
    title: str = ""
    company: str = ""
    open_to: str = ""
    building: str = ""
    linkedin: str = ""
    website: str = ""
    email: str = ""
    positions: list[dict[str, str]] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    education: list[dict[str, str]] = field(default_factory=list)
    certifications: list[dict[str, str]] = field(default_factory=list)
    li_projects: list[dict[str, str]] = field(default_factory=list)
    highlights: list[dict[str, str]] = field(default_factory=list)
    impact: list[str] = field(default_factory=list)
    journey: list[tuple[str, str]] = field(default_factory=list)  # (when, what)
    journey_title: str = ""
    activity: dict[str, Any] = field(default_factory=dict)  # activity.summary


def first_sentences(text: str, limit: int = PITCH_MAX) -> str:
    out = ""
    for s in _SENTENCE.split(" ".join(text.split())):
        if len(out) + len(s) + 1 > limit:
            break
        out = f"{out} {s}".strip()
    if not out and text.strip():
        out = text.strip()[: limit - 1].rstrip() + "…"
    return out


def build(
    li: dict[str, Any],
    facts: dict[str, str],
    settings: dict[str, Any],
    highlights: list[dict[str, str]],
) -> Profile:
    positions = merge_roles(
        list(li.get("positions") or []), settings.get("roles") or []
    )
    current = next((p for p in positions if not p.get("end")), None)
    websites = [str(w) for w in li.get("websites") or []]
    site = facts.get("website") or next(
        (w for w in websites if "linkedin.com" not in w and "github.com" not in w), ""
    )
    return Profile(
        name=str(li.get("name") or facts.get("name") or ""),
        headline=str(
            settings.get("headline")
            or tidy(str(li.get("headline") or ""))
            or facts.get("current_title")
            or ""
        ),
        pitch=settings.get("pitch") or first_sentences(str(li.get("summary") or "")),
        location=str(
            settings.get("location")
            or li.get("location")
            or facts.get("location")
            or ""
        ),
        title=(current or {}).get("title") or facts.get("current_title", ""),
        company=(current or {}).get("company") or facts.get("current_company", ""),
        open_to=str(settings.get("open_to") or ""),
        building=str(settings.get("building") or ""),
        linkedin=facts.get("linkedin", ""),
        website=site,
        email=facts.get("email", "") if settings.get("show_email") else "",
        positions=positions,
        skills=list(settings.get("skills") or [str(s) for s in li.get("skills") or []]),
        education=list(li.get("education") or []),
        certifications=list(li.get("certifications") or []),
        li_projects=list(li.get("projects") or []),
        highlights=highlights,
        impact=impact(positions),
        journey=journey(settings.get("journey") or []),
        journey_title=str(settings.get("journey_title") or ""),
    )


def journey(entries: list[str]) -> list[tuple[str, str]]:
    """``"Jul 2026|Started X"`` -> ``("Jul 2026", "Started X")``; no "|" = no date."""
    out = []
    for e in entries:
        when, _, what = str(e).partition("|") if "|" in str(e) else ("", "", str(e))
        if what.strip():
            out.append((when.strip(), " ".join(what.split())))
    return out


def merge_roles(
    positions: list[dict[str, str]], roles: list[dict[str, str]]
) -> list[dict[str, str]]:
    """LinkedIn roles plus your own; the same company and title is replaced.
    Newest first (a role with no end is current)."""
    from workgraph.agents.career.presence.linkedin import date_key

    def key(p: dict[str, str]) -> tuple[str, str]:
        return (p.get("company", "").lower(), p.get("title", "").lower())

    mine = {key(r): r for r in roles}
    out = [mine.pop(key(p), p) for p in positions] + list(mine.values())
    return sorted(
        out,
        key=lambda p: (date_key(p.get("end", "")), date_key(p.get("start", ""))),
        reverse=True,
    )


def tidy(text: str) -> str:
    """``"Ex- Acme , Example Pay"`` -> ``"Ex-Acme, Example Pay"``."""
    text = re.sub(r"\s+([,.;:])", r"\1", " ".join(text.split()))
    return re.sub(r"(\w)- (\w)", r"\1-\2", text)


_BULLETS = re.compile(r"\s*(?:\n|[●•▪]\s*)\s*")


def impact(positions: list[dict[str, str]], limit: int = IMPACT_MAX) -> list[str]:
    """Bullets of the current and the last job that state a number (latency,
    TPS, users, %), newest first; each ends with the company. Public already:
    they are the developer's own LinkedIn text."""
    out: list[str] = []
    for p in positions[:FOCUS_JOBS]:
        for b in _BULLETS.split(str(p.get("description") or "")):
            b = " ".join(b.split()).rstrip(".")
            if b and re.search(r"(?<![A-Za-z])\d", b) and len(out) < limit:
                out.append(f"{b} ({p.get('company')})" if p.get("company") else b)
    return out


def public_highlights(
    entries: list[dict[str, Any]],
    wanted: list[str],
    private_terms: list[str],
    redactor: Any = None,
) -> list[dict[str, str]]:
    """Chosen confirmed brag entries, redacted, in the chosen order.

    ``redactor`` (a ``career.redact.Redactor``, ADR-0093 §9) then gives the
    remaining names and hosts consistent pseudonyms across all highlights."""
    from workgraph.agents.career import stories

    def clean(text: str) -> str:
        text = stories.sanitise(text, private_terms)
        return str(redactor.redact(text)) if redactor is not None else text

    by_id = {str(e.get("id")): e for e in entries if e.get("status") == "confirmed"}
    out = []
    for key in wanted:
        e = by_id.get(key)
        if not e:
            continue
        out.append(
            {
                k: clean(str(e.get(k) or ""))
                for k in ("title", "result", "number", "action")
            }
        )
    return out


def _pushed_days(repo: dict[str, Any], now: dt.datetime) -> int:
    raw = str(repo.get("pushed_at") or "")
    try:
        when = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return 10_000
    return (now - when).days


def candidates(
    repos: list[dict[str, Any]], login: str, hide: list[str]
) -> list[dict[str, Any]]:
    """Public, own (not a fork), not archived, not the profile repo."""
    hidden = {h.lower() for h in hide} | {login.lower()}
    return [
        r
        for r in repos
        if not r.get("private")
        and not r.get("fork")
        and not r.get("archived")
        and str(r.get("name") or "").lower() not in hidden
    ]


def featured(
    repos: list[dict[str, Any]],
    login: str,
    settings: dict[str, Any],
    limit: int,
    now: dt.datetime | None = None,
) -> list[dict[str, Any]]:
    """Chosen repos first, then the best scored: stars, forks, a description
    and a push in the last 180 days."""
    now = now or dt.datetime.now(dt.UTC)
    pool = candidates(repos, login, settings.get("hide") or [])
    by_name = {str(r.get("name")).lower(): r for r in pool}
    out = [
        by_name[n.lower()]
        for n in settings.get("featured") or []
        if n.lower() in by_name
    ]

    def score(r: dict[str, Any]) -> float:
        s = 3.0 * int(r.get("stargazers_count") or 0) + 2.0 * int(
            r.get("forks_count") or 0
        )
        s += 4.0 if r.get("description") else 0.0
        s += 5.0 if _pushed_days(r, now) <= RECENT_DAYS else 0.0
        return s

    rest = sorted((r for r in pool if r not in out), key=score, reverse=True)
    return (out + rest)[:limit]


def recent_push_days(
    repos: list[dict[str, Any]], now: dt.datetime | None = None
) -> int:
    now = now or dt.datetime.now(dt.UTC)
    days = [_pushed_days(r, now) for r in repos if not r.get("private")]
    return min(days) if days else 10_000
