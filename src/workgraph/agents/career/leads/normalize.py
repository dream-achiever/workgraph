# SPDX-License-Identifier: Apache-2.0
"""One lead shape for every source, canonical URLs and the dedupe key.

Everything in a lead came from a stranger's post: it is text, shown escaped
and only ever given to a local model as data.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import email.utils
import html
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from workgraph.agents.career.store import short_id
from workgraph.agents.study import feeds

_TRACKING = re.compile(r"^(utm_|ref$|source$|src$|gh_src$|lever-source|fbclid|gclid)")


@dataclass
class Lead:
    source: str  # sources.toml name, shown as "via <label>"
    label: str
    url: str
    title: str
    company: str
    posted: str = ""  # YYYY-MM-DD
    posted_at: str = ""  # exact UTC time (YYYY-MM-DDTHH:MM:SSZ), when posted
    location: str = ""  # the post's own location/eligibility text
    types: list[str] = field(default_factory=list)  # posted engagement types
    pay: str = ""
    text: str = ""  # plain description, capped
    tz_offsets: list[float] = field(default_factory=list)  # posted UTC offsets (hours)
    tags: list[str] = field(default_factory=list)
    # filled later
    id: str = ""
    night: str = ""  # async | fit | partial | no | unknown
    night_why: str = ""
    overlap_hours: float | None = None
    eligible: bool = True
    eligible_why: str = ""
    engagement: list[str] = field(
        default_factory=list
    )  # contract | part-time | full-time
    ai: float = 0.0
    goal: float = 0.0  # fit to the developer's goal (goal.py); 0 when goal is off
    goal_why: str = ""
    pay_hourly: float = 0.0  # best posted pay, est. USD/hour (pay.py); 0 = none
    skills_hit: list[str] = field(default_factory=list)
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    model: str = ""  # model that read the hours, when the rules could not

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Lead:
        known = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        if isinstance(known.get("title"), str):  # leads saved before dedupe trimmed it
            known["title"] = " ".join(known["title"].split())
        return cls(**known)


def canonical_url(url: str) -> str:
    """https, lower-case host, no fragment, no tracking parameters."""
    parts = urllib.parse.urlsplit(url.strip())
    query = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if not _TRACKING.match(k.lower())
    ]
    scheme = "https" if parts.scheme in ("http", "https") else parts.scheme
    path = parts.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit(
        (scheme, parts.netloc.lower(), path, urllib.parse.urlencode(query), "")
    )


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def key(lead: Lead) -> str:
    """Same company + same title = same job, whichever board posted it."""
    return short_id(_norm(lead.company), _norm(lead.title))


_ANCHOR = re.compile(
    r"<a\b[^>]*?href\s*=\s*[\"']([^\"']+)[\"'][^>]*>(.*?)</a\s*>", re.I | re.S
)


def _keep_href(m: re.Match[str]) -> str:
    href, inner = m.group(1).strip(), m.group(2)
    if not href.lower().startswith(("http://", "https://")) or href in inner:
        return inner
    return f"{inner} <{href}>"


def plain(html_or_text: str, cap: int = 6000) -> str:
    """Plain text; a link's target stays visible ("Apply here <https://...>") so
    the direct application form can be found later (ADR-0085)."""
    raw = html_or_text or ""
    if "&lt;a" in raw.lower():
        raw = html.unescape(raw)
    if "<a" in raw.lower():
        raw = _ANCHOR.sub(lambda m: html.escape(_keep_href(m), quote=False), raw)
    return feeds.text_of(raw)[:cap]


def date_of(value: Any) -> str:
    """YYYY-MM-DD from an ISO string, epoch seconds or epoch milliseconds."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        n = float(value)
        if n > 1e12:
            n /= 1000
        try:
            return dt.datetime.fromtimestamp(n, dt.UTC).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value).strip()
    with_tz = text.replace("Z", "+00:00")
    try:
        return dt.datetime.fromisoformat(with_tz).date().isoformat()
    except ValueError:
        pass
    parsed = feeds.parse_date(text)
    return parsed.isoformat() if parsed else ""


def stamp_of(value: Any) -> str:
    """Exact UTC time ``YYYY-MM-DDTHH:MM:SSZ`` from an ISO string with a time,
    epoch seconds or epoch milliseconds; "" when only a date (or nothing) is
    known: a bare date says nothing about minutes."""
    if value in (None, ""):
        return ""
    when: dt.datetime | None = None
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        n = float(value)
        if n > 1e12:
            n /= 1000
        try:
            when = dt.datetime.fromtimestamp(n, dt.UTC)
        except (OverflowError, OSError, ValueError):
            return ""
    else:
        text = str(value).strip()
        if "T" in text or " " in text.strip():
            try:
                when = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                with contextlib.suppress(TypeError, ValueError, IndexError):
                    when = email.utils.parsedate_to_datetime(text)  # RSS pubDate
    if when is None:
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    return when.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def minutes_since(lead: Lead, now: dt.datetime) -> float | None:
    """Minutes from the post's exact time to ``now``; None without one."""
    if not lead.posted_at:
        return None
    try:
        when = dt.datetime.fromisoformat(lead.posted_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, (now.astimezone(dt.UTC) - when).total_seconds() / 60)


def dedupe(
    leads: list[Lead], prefer: Callable[[Lead], bool] | None = None
) -> list[Lead]:
    """First lead per job key and per canonical URL wins; later boards add no row.

    With ``prefer`` (e.g. "you may be hired from its location"), a later copy
    of the same job replaces a kept one that fails it while the copy passes:
    a role posted in several cities keeps the city the developer can take.
    """
    seen_urls: set[str] = set()
    at: dict[str, int] = {}
    out: list[Lead] = []
    for lead in leads:
        lead.url = canonical_url(lead.url)
        lead.title = " ".join(lead.title.split())  # same key: _norm drops spaces
        k = key(lead)
        if lead.url in seen_urls:
            continue
        seen_urls.add(lead.url)
        lead.id = k
        if k in at:
            i = at[k]
            if prefer is not None and not prefer(out[i]) and prefer(lead):
                out[i] = lead
            continue
        at[k] = len(out)
        out.append(lead)
    return out
