# SPDX-License-Identifier: Apache-2.0
"""Job postings you opened, from their URL and page title (ADR-0077 §33).

Applicant-tracking sites put the company in the URL or the title in a few
fixed shapes. This turns one visited page into ``Job(company, role, key)``
or None; listing pages, unsubscribe links and search pages give None. The
role words then say which interview rounds to expect (:func:`rounds_for`).
Pure functions, no I/O.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass


@dataclass(frozen=True)
class Job:
    company: str
    role: str
    key: str  # ats:company:job-id, the same for the job, apply and thanks pages
    url: str


_ID = re.compile(r"^[0-9A-Za-z-]{6,}$")
_TAIL = {"apply", "application", "thanks", "success", "j", "jobs"}


def _slug_name(slug: str) -> str:
    return " ".join(w.capitalize() for w in re.split(r"[-_]+", slug) if w)


def _split_title(title: str, *seps: str) -> list[str]:
    for sep in seps:
        if sep in title:
            return [p.strip() for p in title.split(sep) if p.strip()]
    return [title.strip()]


def parse(url: str, title: str) -> Job | None:
    """The job behind one visited page, or None."""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc.lower().removeprefix("www.")
    segs = [s for s in parts.path.split("/") if s]
    title = re.sub(r"\s+", " ", title or "").strip()
    ids = [s for s in segs[1:] if s.lower() not in _TAIL and _ID.match(s)]
    if host.endswith("lever.co") and len(segs) >= 2 and ids:
        bits = _split_title(title, " - ")
        company = bits[0] if len(bits) > 1 else _slug_name(segs[0])
        role = bits[-1] if len(bits) > 1 else ""
        return Job(company, role, f"lever:{segs[0]}:{ids[0]}", url)
    if host.endswith("ashbyhq.com") and len(segs) >= 2 and ids:
        role, _, company = title.partition(" @ ")
        return Job(
            company.strip() or _slug_name(segs[0]),
            role.strip() if company else "",
            f"ashby:{segs[0]}:{ids[0]}",
            url,
        )
    if host.endswith("greenhouse.io") and "jobs" in segs:
        i = segs.index("jobs")
        if i + 1 < len(segs) and segs[i + 1].isdigit():
            m = re.match(r"Job Application for (.+?) at (.+)$", title)
            company = m[2] if m else _slug_name(segs[0])
            return Job(company, m[1] if m else "", f"gh:{segs[0]}:{segs[i + 1]}", url)
    if host.endswith("workable.com") and "j" in segs:
        i = segs.index("j")
        slug = segs[0] if host.startswith("apply.") else host.split(".")[0]
        if i + 1 < len(segs):
            bits = [b for b in _split_title(title, " - ") if b != "Application"]
            company = bits[-1] if len(bits) > 1 else _slug_name(slug)
            role = " - ".join(bits[:-1]) if len(bits) > 1 else ""
            return Job(company, role, f"workable:{slug}:{segs[i + 1]}", url)
    if ".myworkdayjobs.com" in host and "job" in segs:
        company = _slug_name(host.split(".")[0])
        return Job(
            company,
            title if title != "Search for Jobs" else "",
            f"workday:{host}:{segs[-1]}",
            url,
        )
    if host.endswith("linkedin.com") and segs[:2] == ["jobs", "view"] and len(segs) > 2:
        bits = _split_title(title, " | ")
        if len(bits) >= 3:
            m = re.search(r"(\d{6,})$", segs[2])
            return Job(
                bits[1], bits[0], f"linkedin:{m[1] if m else segs[2][-40:]}", url
            )
        m = re.match(r"(.+?) hiring (.+?) in ", title)
        if m:
            return Job(m[1], m[2], f"linkedin:{segs[2][-40:]}", url)
    return None


# Role words -> the rounds such a loop usually has (a company's own page,
# ``study target add --rounds``, overrides this guess).
ROUND_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        r"forward[- ]deployed|solutions? engineer|field engineer|deployment strategist",
        ("dsa", "fde", "scenario", "behavioural"),
    ),
    (
        r"\bai\b|\bml\b|machine learning|llm|genai|agent|applied scientist|model",
        ("dsa", "ai", "hld", "behavioural"),
    ),
    (r"staff|principal|architect", ("hld", "lld", "dsa", "scenario", "behavioural")),
    (r"senior|sde[- ]?(3|iii|4)|lead", ("dsa", "lld", "hld", "behavioural")),
)
DEFAULT_ROUNDS = ("dsa", "lld", "hld", "behavioural")


def rounds_for(role: str) -> tuple[str, ...]:
    text = role.lower()
    for pattern, rounds in ROUND_WORDS:
        if re.search(pattern, text):
            return rounds
    return DEFAULT_ROUNDS
