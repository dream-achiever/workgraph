# SPDX-License-Identifier: Apache-2.0
"""Read LinkedIn's "Save to PDF" profile (ADR-0091).

Any member can download it at once (profile > More > Save to PDF), while the
data export arrives by email later. ``pdftotext`` (poppler) turns it into
plain text: a sidebar (Contact, Top Skills, Languages, Certifications) and
then the name, headline, location, Summary, Experience and Education. This
module returns the same dict as ``linkedin.parse`` so the rest of presence
does not care which file it came from. Only what the PDF states is kept.
"""

from __future__ import annotations

import calendar
import html
import re
from pathlib import Path
from typing import Any

SIDEBAR = (
    "Contact",
    "Top Skills",
    "Languages",
    "Certifications",
    "Honors-Awards",
    "Publications",
    "Patents",
)
_MONTHS = "|".join(calendar.month_name[1:])
_MONTH = rf"(?:{_MONTHS})"
_WHEN = rf"(?:{_MONTH} )?\d{{4}}"
_DATES = re.compile(rf"^({_WHEN}) - (Present|{_WHEN})(?: \(.*\))?$")
_DURATION = re.compile(r"^\d+ (?:years?|months?)(?: \d+ months?)?$")
_PAGE = re.compile(r"^Page \d+ of \d+$")
_BULLET = re.compile(r"^[●•▪◦\-*]\s*")
_URL_TYPE = re.compile(r"^(\S+)\s+\((\w[\w ]*)\)$")
_NAME = re.compile(r"^[A-Z][\w.'-]*(?: [A-Z][\w.'-]*){1,3}$")


def _lines(text: str) -> tuple[list[str], set[int]]:
    """Non-empty lines, and the indices of those that follow a blank line
    (a company name always does; a wrapped bullet never does)."""
    out: list[str] = []
    fresh: set[int] = set()
    blank = True
    for raw in html.unescape(text).replace("\f", "\n").splitlines():
        ln = " ".join(raw.split())
        if not ln:
            blank = True
        elif not _PAGE.match(ln):
            if blank:
                fresh.add(len(out))
            out.append(ln)
            blank = False
    return out, fresh


def _short_date(text: str) -> str:
    parts = text.split()
    return f"{parts[0][:3]} {parts[1]}" if len(parts) == 2 else text


def _contact_urls(items: list[str]) -> list[str]:
    joined: list[str] = []
    for ln in items:
        if joined and joined[-1].endswith("/"):
            joined[-1] += ln
        else:
            joined.append(ln)
    urls = []
    for ln in joined:
        m = _URL_TYPE.match(ln)
        if m and "." in m[1] and "@" not in m[1]:
            url = m[1] if m[1].startswith("http") else f"https://{m[1]}"
            urls.append(url)
    return urls


def _role_bodies(exp: list[str], fresh: set[int]) -> list[dict[str, str]]:
    dates = [i for i, ln in enumerate(exp) if _DATES.match(ln)]
    roles: list[dict[str, str]] = []
    starts: list[int] = []
    company = ""
    for d in dates:
        title = exp[d - 1] if d >= 1 else ""
        prev = exp[d - 2] if d >= 2 else ""
        start = d - 1
        if _DURATION.match(prev) and d >= 3:  # several roles at one company
            company, start = exp[d - 3], d - 3
        elif prev and (d - 2 in fresh or d == 2) and not _BULLET.match(prev):
            company, start = prev, d - 2
        starts.append(start)
        m = _DATES.match(exp[d])
        assert m
        roles.append(
            {
                "company": company,
                "title": title,
                "start": _short_date(m[1]),
                "end": "" if m[2] == "Present" else _short_date(m[2]),
                "_from": str(d + 1),
            }
        )
    for i, role in enumerate(roles):
        lo = int(role.pop("_from"))
        hi = starts[i + 1] if i + 1 < len(roles) else len(exp)
        body = exp[lo:hi]
        role["location"] = ""
        if (
            body
            and not _BULLET.match(body[0])
            and len(body[0]) <= 60
            and not body[0].endswith(".")
        ):
            role["location"] = body.pop(0)
        bullets: list[str] = []
        for ln in body:
            if _BULLET.match(ln) or not bullets:
                bullets.append(_BULLET.sub("", ln))
            else:
                bullets[-1] += " " + ln
        role["description"] = "\n".join(b.strip() for b in bullets if b.strip())
    return roles


def _education(edu: list[str]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for ln in edu:
        if out and ("·" in ln or re.search(r"\(\d{4}", ln)):
            degree, _, when = ln.partition("·")
            years = re.findall(r"\d{4}", when or ln)
            out[-1]["degree"] = degree.strip().rstrip(",")
            out[-1]["start"] = years[0] if years else ""
            out[-1]["end"] = years[1] if len(years) > 1 else ""
        else:
            out.append({"school": ln, "degree": "", "start": "", "end": ""})
    return out


def parse_text(text: str) -> dict[str, Any]:
    lines, fresh = _lines(text)
    heads = [i for i, ln in enumerate(lines) if ln in ("Summary", "Experience")]
    if not heads:
        raise ValueError("no Summary or Experience heading: not a LinkedIn profile PDF")
    s = heads[0]
    location = lines[s - 1] if s >= 1 else ""
    j = s - 2
    headline = [lines[j]] if j >= 0 else []
    j -= 1
    while j >= 0 and not _NAME.match(lines[j]) and len(headline) < 3:
        headline.insert(0, lines[j])
        j -= 1
    name = lines[j] if j >= 0 else ""

    side: dict[str, list[str]] = {}
    current = ""
    for ln in lines[: max(j, 0)]:
        if ln in SIDEBAR:
            current = ln
            side[current] = []
        elif current:
            side[current].append(ln)

    def section(title: str, stop: tuple[str, ...]) -> list[str]:
        if title not in lines[s:]:
            return []
        i = lines.index(title, s) + 1
        k = i
        while k < len(lines) and lines[k] not in stop:
            k += 1
        return lines[i:k]

    summary = " ".join(section("Summary", ("Experience", "Education")))
    exp = section("Experience", ("Education",))
    exp_at = lines.index("Experience", s) + 1 if exp else 0
    exp_fresh = {i - exp_at for i in fresh if i >= exp_at}
    edu = section("Education", ())
    certs = [
        {"name": c, "authority": "", "url": ""} for c in side.get("Certifications", [])
    ]
    return {
        "name": name,
        "headline": " ".join(headline),
        "summary": summary,
        "location": location,
        "websites": _contact_urls(side.get("Contact", [])),
        "positions": _role_bodies(exp, exp_fresh),
        "skills": side.get("Top Skills", []),
        "education": _education(edu),
        "certifications": certs,
        "projects": [],
    }


def parse(path: Path) -> dict[str, Any]:
    from workgraph.agents.career.leads.resumes import read_text

    text = read_text(path)
    if not text.strip():
        raise ValueError(f"{path}: no text in the PDF (is pdftotext installed?)")
    return parse_text(text)
