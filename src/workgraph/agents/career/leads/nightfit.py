# SPDX-License-Identifier: Apache-2.0
"""Can the developer take this job from where they are, in their own hours?

Two rules, no model:

* ``eligibility``: a post limited to countries or regions the developer did
  not list (``country``, ``regions``), or on-site/hybrid, is dropped. Hours
  never fix this: a "US only" role cannot hire from elsewhere at any time.
* ``night_fit``: the hours a post asks for (async, a named zone, an offset,
  explicit hours, "N hours overlap") against the developer's window, with
  DST from ``zoneinfo`` on the run's date. Verdicts: ``async``, ``fit``
  (overlap at least the required hours), ``partial`` (at least 1 h),
  ``no``, ``unknown`` (the post says nothing the rules can read; the local
  model may read it later, quoting the sentence it used).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from workgraph.agents.career.leads.config import LeadsConfig
from workgraph.agents.career.leads.normalize import Lead

# --------------------------------------------------------------- eligibility

_WORLD = re.compile(
    r"(?i)\b(worldwide|anywhere|global(ly)?|international|any (location|country)|"
    r"remote\s*\(?\s*(global|worldwide|anywhere)|all countries|work from anywhere)\b"
)
_NOT_REMOTE = re.compile(
    r"(?i)\b(on-?site|in[- ]office|hybrid|office[- ]based|relocat\w+)\b"
)
_REMOTE = re.compile(r"(?i)\bremote\b")
# "Location: Brazil" in the post (a word list, so "Location: we are remote
# first" names no place); only places in ``keywords.toml`` [places] count.
_LOCATION_LINE = re.compile(r"(?i)\blocation\s*:\s*([a-z][a-z ,./&-]{1,40})")
_ANY_IN = re.compile(
    r"(?i)^\s*any\s*(?:where|location)\s*(?:in\b)?\s*[,:(\u2013-]?\s*(?P<place>.+?)\)?\s*$"
)
_NOT_REMOTE_TAG = re.compile(r"(?i)\((on-?site|hybrid|in[- ]office)\)|\bonsite only\b")
_RESTRICT = re.compile(
    r"(?i)\b(?:(?P<a>us|u\.s\.|usa|united states|canada|uk|eu|europe|emea|"
    r"americas|north america|latam|apac|australia|germany|france|india)"
    r"[- ](?:only|based only|residents only)"
    r"|must (?:be )?(?:based|located|resid\w*|liv\w*) (?:in|within) (?:the )?"
    r"(?P<b>[a-z .]{2,30}?)\b(?=[,.;)]|\s(?:and|or|to|with)\b|$)"
    r"|authori[sz]ed to work in (?:the )?"
    r"(?P<c>us|u\.s\.|usa|united states|uk|canada|eu|europe)"
    r"|(?P<d>us|u\.s\.) citizens?(?:hip)?\b|security clearance)"
)


def _mentions(text: str, words: list[str]) -> bool:
    low = text.lower()
    return any(re.search(rf"\b{re.escape(w)}\b", low) for w in words)


_REMOTE_WORDS = re.compile(
    r"(?i)\b(fully|full|100%|remote[- ](first|friendly|ok|only)|remote|"
    r"work from home|wfh|distributed|location type|domain|varies between|based|"
    r"anywhere)\b|[\u221a\u2713()\[\]:]"
)


def _place_words(loc: str) -> str:
    """The location with remote-ish words removed: what is left names places."""
    return " ".join(_REMOTE_WORDS.sub(" ", loc).split()).strip(" ,;/|-")


def title_places(title: str) -> list[str]:
    """Countries or regions a job title names (``keywords.toml`` ``[places]``)."""
    from workgraph.agents.career.leads.rank import words as _words

    table = _words().get("places") or {}
    low = title.lower()
    found = [
        c for c in table.get("countries", []) if re.search(rf"\b{re.escape(c)}\b", low)
    ]
    found += [
        c for c in table.get("codes", []) if re.search(rf"\b{re.escape(c)}\b", title)
    ]
    return found


def eligibility(lead: Lead, cfg: LeadsConfig) -> tuple[bool, str]:
    """(eligible, why). Unknown location = eligible (the post said nothing)."""
    words = cfg.eligible_words()
    loc = " ".join(lead.location.split())
    head = f"{lead.title}. {lead.location}. {lead.text[:2500]}"
    if _NOT_REMOTE.search(loc) and not _REMOTE.search(loc):
        return False, f"not remote ({loc[:60]})"
    if _NOT_REMOTE_TAG.search(f"{lead.title} {loc}"):
        return False, f"not remote ({loc[:60] or lead.title[:60]})"
    m = _RESTRICT.search(head)
    if m:
        place = next((g for g in m.groups() if g), m.group(0))
        if not (words and _mentions(place, words)):
            return False, f"limited: {m.group(0).strip()[:60]}"
    said = _LOCATION_LINE.search(lead.text[:2500])  # "Location : Brazil"
    if said:
        named = title_places(said.group(1))
        if named and not any(_mentions(p, words) for p in named):
            return False, f"limited: {said.group(0).strip()[:60]}"
    named = title_places(lead.title)
    if (
        named
        and not _WORLD.search(lead.title)
        and not any(_mentions(p, words) for p in named)
    ):
        return False, f"limited: {', '.join(named[:3])} (in the title)"
    m = _ANY_IN.match(loc)  # "Any location, United States" = anywhere in the US
    place = _place_words(m.group("place")) if m else ""
    if place and not re.search(r"(?i)\b(world|globe|earth)\b", place):
        if words and _mentions(place, words):
            return True, f"open to {loc[:60]}"
        return False, f"limited to {loc[:60]}"
    if not loc or _WORLD.search(loc):
        return True, "worldwide" if loc else "no location limit posted"
    if not _place_words(_NOT_REMOTE.sub(" ", loc)):
        return True, "remote, no location limit posted"
    if words and _mentions(loc, words):
        return True, f"open to {loc[:60]}"
    if re.search(r"(?i)time ?zones?", loc):
        return True, f"hours limit only ({loc[:60]})"  # night_fit reads it
    return False, f"limited to {loc[:60]}"


# ----------------------------------------------------------------- night fit

_ASYNC = re.compile(
    r"(?i)\b(async(hronous)?(-first| first| work| team| culture)?|fully flexible|"
    r"flexible (working )?hours|flexible schedule|work (any|your own) hours|"
    r"set your own (hours|schedule)|no fixed hours|any time ?zone|work whenever|"
    r"choose (your|the) (own )?(hours|schedule)|you choose (the|your) hours|"
    r"on your own schedule|schedule:\s*flexible|flexible\W{1,3}you choose|"
    r"work at your own pace|self[- ]paced|whenever (it )?suits you)\b"
)

# zone words -> IANA zones (several = the post accepts any of them)
_ZONES: list[tuple[re.Pattern[str], tuple[str, ...], str]] = [
    (
        re.compile(
            r"(?i)\b(us|u\.s\.|american|north american?) "
            r"(time ?zones?|hours|business hours)\b"
        ),
        ("America/New_York", "America/Los_Angeles"),
        "US",
    ),
    (
        re.compile(
            r"\b(EST|EDT)\b|(?i:\beastern (standard )?time\b|\beastern hours\b)"
        ),
        ("America/New_York",),
        "US Eastern",
    ),
    (
        re.compile(r"\b(CST|CDT)\b|(?i:\bcentral (standard )?time\b(?! europe))"),
        ("America/Chicago",),
        "US Central",
    ),
    (
        re.compile(r"\b(MST|MDT)\b|(?i:\bmountain (standard )?time\b)"),
        ("America/Denver",),
        "US Mountain",
    ),
    (
        re.compile(
            r"\b(PST|PDT)\b|(?i:\bpacific (standard )?time\b|\bpacific hours\b)"
        ),
        ("America/Los_Angeles",),
        "US Pacific",
    ),
    (
        re.compile(
            r"\b(BST|GMT)\b(?!\s*[+-]\s*\d)"
            r"|(?i:\buk (time|hours|business hours)\b|\blondon time\b)"
        ),
        ("Europe/London",),
        "UK",
    ),
    (
        re.compile(
            r"\b(CET|CEST)\b|(?i:\bcentral europe(an)? (standard )?time\b"
            r"|\beuropean (time ?zones?|hours|business hours)\b)"
        ),
        ("Europe/Berlin",),
        "Central Europe",
    ),
    (re.compile(r"\b(EET|EEST)\b"), ("Europe/Athens",), "Eastern Europe"),
    (
        re.compile(r"\bIST\b|(?i:\bindia(n)? (standard )?(time|hours)\b)"),
        ("Asia/Kolkata",),
        "India",
    ),
    (
        re.compile(r"\b(SGT)\b|(?i:\bsingapore time\b)"),
        ("Asia/Singapore",),
        "Singapore",
    ),
    (
        re.compile(r"\b(AEST|AEDT)\b|(?i:\baustralian (eastern )?(time|hours)\b)"),
        ("Australia/Sydney",),
        "Australia East",
    ),
    (re.compile(r"\bJST\b"), ("Asia/Tokyo",), "Japan"),
    (
        re.compile(r"(?i)\b(latam|latin american?) (time ?zones?|hours)\b|\bBRT\b"),
        ("America/Sao_Paulo",),
        "LATAM",
    ),
]
# bare "ET"/"PT"/"CT"/"MT" only next to a time or "time zone"/"hours"
_SHORT = re.compile(
    r"(?:\d\s*(?:am|pm|AM|PM)?\s*|\b)(ET|PT|CT|MT)\b"
    r"(?=\s*(?:time ?zone|timezone|hours|business|overlap|\)|,|\.|$))"
)
_SHORT_ZONE = {
    "ET": ("America/New_York", "US Eastern"),
    "PT": ("America/Los_Angeles", "US Pacific"),
    "CT": ("America/Chicago", "US Central"),
    "MT": ("America/Denver", "US Mountain"),
}
_OFFSET = re.compile(r"\b(?:UTC|GMT)\s*([+\-\u2212])\s*(\d{1,2})(?::?(\d{2}))?\b")
_HOURS = re.compile(
    r"(?i)\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:-|\u2013|\u2014|to|until)\s*"
    r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*\(?\s*"
    r"(EST|EDT|ET|CST|CDT|CT|PST|PDT|PT|MST|MT|GMT|BST|UTC|CET|CEST|IST|AEST|SGT)\b"
)
_NEED = re.compile(
    r"(?i)\b(?:at least |minimum (?:of )?|min\.? )?(\d{1,2})(?:\+|\s*-\s*\d{1,2})?"
    r"\s*(?:h|hrs?|hours?)\s+(?:of\s+)?(?:daily\s+)?(?:overlap|overlapping)"
    r"|overlap(?:ping)?\s+(?:of\s+|by\s+)?(?:at least\s+)?(\d{1,2})\s*"
    r"(?:h|hrs?|hours?)\b"
)
_ABBR_ZONE = {
    "EST": "America/New_York",
    "EDT": "America/New_York",
    "ET": "America/New_York",
    "CST": "America/Chicago",
    "CDT": "America/Chicago",
    "CT": "America/Chicago",
    "MST": "America/Denver",
    "MT": "America/Denver",
    "PST": "America/Los_Angeles",
    "PDT": "America/Los_Angeles",
    "PT": "America/Los_Angeles",
    "GMT": "Europe/London",
    "BST": "Europe/London",
    "UTC": "UTC",
    "CET": "Europe/Berlin",
    "CEST": "Europe/Berlin",
    "IST": "Asia/Kolkata",
    "AEST": "Australia/Sydney",
    "SGT": "Asia/Singapore",
}


@dataclass
class Span:
    """Working hours the post asks for, in one zone."""

    label: str
    zone: dt.tzinfo
    start: int = 9 * 60  # minutes after midnight, local to ``zone``
    end: int = 17 * 60


def _fixed(hours: float) -> dt.tzinfo:
    return dt.timezone(dt.timedelta(minutes=round(hours * 60)))


def _fmt_off(hours: float) -> str:
    sign = "+" if hours >= 0 else "-"
    h = abs(hours)
    mins = f":{round((h % 1) * 60):02d}" if h % 1 else ""
    return f"UTC{sign}{int(h)}{mins}"


def _hm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _clock(h: str, m: str | None, ampm: str | None) -> int:
    hour = int(h) % 24
    if ampm:
        hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
    return hour * 60 + int(m or 0)


def spans(lead: Lead, user_offset: float | None = None) -> list[Span]:
    """Every working-hours span the post names (title, location, text)."""
    text = f"{lead.title}\n{lead.location}\n{lead.text[:5000]}"
    out: list[Span] = []
    for m in _HOURS.finditer(text):
        start = _clock(m.group(1), m.group(2), m.group(3) or m.group(6))
        end = _clock(m.group(4), m.group(5), m.group(6))
        if start == end:
            continue
        zone = _ABBR_ZONE[m.group(7).upper()]
        out.append(Span(f"{m.group(0).strip()}", ZoneInfo(zone), start, end))
    if out:
        return out  # explicit hours beat zone names
    seen: set[str] = set()
    for pattern, zones, label in _ZONES:
        if pattern.search(text):
            for z in zones:
                if z not in seen:
                    seen.add(z)
                    out.append(
                        Span(
                            (
                                label
                                if len(zones) == 1
                                else f"{label} ({z.split('/')[-1].replace('_', ' ')})"
                            ),
                            ZoneInfo(z),
                        )
                    )
    for m in _SHORT.finditer(text):
        z, label = _SHORT_ZONE[m.group(1)]
        if z not in seen:
            seen.add(z)
            out.append(Span(label, ZoneInfo(z)))
    for m in _OFFSET.finditer(text):
        hours = int(m.group(2)) + int(m.group(3) or 0) / 60
        hours = -hours if m.group(1) in "-\u2212" else hours
        if -12 <= hours <= 14:
            key = f"off{hours}"
            if key not in seen:
                seen.add(key)
                out.append(Span(_fmt_off(hours), _fixed(hours)))
    offsets = sorted(set(lead.tz_offsets))
    if offsets and not (
        user_offset is not None and any(abs(o - user_offset) <= 0.5 for o in offsets)
    ):
        for o in offsets:
            if -12 <= o <= 14 and f"off{o}" not in seen:
                seen.add(f"off{o}")
                out.append(Span(_fmt_off(o), _fixed(o)))
    return out


def required_overlap(lead: Lead) -> float | None:
    m = _NEED.search(f"{lead.title} {lead.text[:5000]}")
    if not m:
        return None
    n = float(m.group(1) or m.group(2))
    return n if 0 < n <= 12 else None


def _intervals(
    day: dt.date, tz: dt.tzinfo, start: int, end: int
) -> list[tuple[dt.datetime, dt.datetime]]:
    out = []
    for d in (day - dt.timedelta(days=1), day, day + dt.timedelta(days=1)):
        a = dt.datetime.combine(d, dt.time(start // 60, start % 60), tz)
        b = dt.datetime.combine(d, dt.time(end // 60, end % 60), tz)
        if b <= a:
            b += dt.timedelta(days=1)
        out.append((a, b))
    return out


def overlap(cfg: LeadsConfig, span: Span, day: dt.date) -> tuple[float, str]:
    """Hours of ``span`` inside the developer's window, and the span in their clock."""
    ws, we = cfg.window_minutes()
    me = cfg.zone()
    a0 = dt.datetime.combine(day, dt.time(ws // 60, ws % 60), me)
    b0 = a0 + dt.timedelta(minutes=(we - ws) % 1440 or 1440)
    best, shown = 0.0, ""
    for a, b in _intervals(day, span.zone, span.start, span.end):
        lo, hi = max(a, a0), min(b, b0)
        hours = max(0.0, (hi - lo).total_seconds() / 3600)
        if hours > best or not shown:
            best = max(best, hours)
            shown = f"{a.astimezone(me):%H:%M}-{b.astimezone(me):%H:%M}"
    return best, shown


def user_offset(cfg: LeadsConfig, day: dt.date) -> float:
    off = dt.datetime.combine(day, dt.time(12), cfg.zone()).utcoffset()
    return (off.total_seconds() / 3600) if off else 0.0


def night_fit(
    lead: Lead, cfg: LeadsConfig, day: dt.date
) -> tuple[str, str, float | None]:
    """(verdict, why, best overlap hours)."""
    text = f"{lead.title}\n{lead.location}\n{lead.text[:5000]}"
    found = spans(lead, user_offset(cfg, day))
    need = required_overlap(lead) or cfg.min_overlap_hours
    need = min(need, cfg.window_hours())
    if not found:
        m = _ASYNC.search(text)
        if m:
            return "async", f'async: "{m.group(0)}"', None
        if lead.tz_offsets:
            return "unknown", "accepts candidates in your zone; hours not posted", None
        return "unknown", "no hours or zone posted", None
    best_h, best_why = -1.0, ""
    for s in found:
        hours, shown = overlap(cfg, s, day)
        if hours > best_h:
            best_h = hours
            hh = f"{_hm(s.start)}-{_hm(s.end)}"
            best_why = (
                f"{s.label} {hh} = {shown} your time; {hours:.1f} h in your window"
            )
    if _ASYNC.search(text) and best_h < need:
        return "async", f"async, with {best_why}", round(best_h, 1)
    if cfg.any_hours:  # available at any hour: posted hours always fit
        return "fit", f"any hours: {best_why}", round(best_h, 1)
    if best_h >= need:
        verdict = "fit"
    elif best_h >= 1:
        verdict = "partial"
    else:
        verdict = "no"
    return (
        verdict,
        best_why + (f" (needs {need:g} h)" if verdict != "fit" else ""),
        round(best_h, 1),
    )


def apply(lead: Lead, cfg: LeadsConfig, day: dt.date) -> Lead:
    lead.eligible, lead.eligible_why = eligibility(lead, cfg)
    lead.night, lead.night_why, lead.overlap_hours = night_fit(lead, cfg, day)
    return lead
