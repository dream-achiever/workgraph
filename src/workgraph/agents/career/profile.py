# SPDX-License-Identifier: Apache-2.0
"""The applicant's own facts for application forms (ADR-0085).

``~/.agents/career/profile.json`` (owner-only) holds what forms ask again
and again: name, email, phone, links, where you live, work authorisation,
notice, hours, rate. ``from_resume`` seeds it from a résumé (the name line,
the email, the phone, and the link targets inside a PDF); the developer sets
the rest with ``career profile set``. Nothing here is ever sent anywhere: the
board shows the values so the developer can paste them.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from workgraph.agents.career.store import career_dir, read_obj, write_obj
from workgraph.agents.context import HubPaths

# key -> what it is (shown by `career profile show`)
FIELDS: dict[str, str] = {
    "name": "full name as on your résumé",
    "email": "email for applications",
    "phone": "phone with country code",
    "location": "city, country you live in",
    "country": "country you live in (for country pickers)",
    "linkedin": "LinkedIn URL",
    "github": "GitHub URL",
    "website": "portfolio or personal site URL",
    "current_company": "current or last employer",
    "current_title": "current or last job title",
    "years": "years of professional experience",
    "authorized": "where you may work without a visa (e.g. India)",
    "sponsorship": "do you need visa sponsorship for the role's country (yes/no)",
    "notice": "when you can start (e.g. immediately, 2 weeks)",
    "hours": "hours per week you can give (e.g. 25-30)",
    "rate": "expected hourly rate in USD (number)",
    "salary": "expected yearly pay, if a form asks (text)",
    "pronouns": "optional",
}


def profile_path(paths: HubPaths) -> Path:
    return career_dir(paths) / "profile.json"


def load(paths: HubPaths) -> dict[str, str]:
    raw = read_obj(profile_path(paths))
    return {k: str(v) for k, v in raw.items() if k in FIELDS and str(v).strip()}


def save(paths: HubPaths, prof: dict[str, str]) -> None:
    write_obj(profile_path(paths), {k: v for k, v in prof.items() if k in FIELDS})


def set_value(paths: HubPaths, key: str, value: str) -> dict[str, str]:
    if key not in FIELDS:
        raise ValueError(f"no profile field {key!r}; one of {', '.join(FIELDS)}")
    if key == "rate" and value:
        float(value)  # a number, so forms and the page can compare it
    if key == "sponsorship" and value and value.lower() not in ("yes", "no"):
        raise ValueError("sponsorship: yes or no")
    prof = load(paths)
    if value:
        prof[key] = value.strip()
    else:
        prof.pop(key, None)
    save(paths, prof)
    return prof


def first_last(name: str) -> tuple[str, str]:
    parts = name.split()
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:])


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?:\+\d{1,3}[\s-]?)?(?:\d[\s-]?){9,12}\d")
_PDF_URI = re.compile(rb"/URI\s*\((https?://[^)]+)\)")


def from_resume(text: str, pdf_bytes: bytes = b"") -> dict[str, str]:
    """Facts a résumé states outright; nothing is guessed."""
    out: dict[str, str] = {}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines and len(lines[0].split()) <= 5 and not _EMAIL.search(lines[0]):
        out["name"] = lines[0].title() if lines[0].isupper() else lines[0]
    m = _EMAIL.search(text)
    if m:
        out["email"] = m.group(0)
    m = _PHONE.search(text)
    if m:
        out["phone"] = " ".join(m.group(0).split())
    links = [u.decode("utf-8", "replace") for u in _PDF_URI.findall(pdf_bytes)]
    links += re.findall(r"https?://[^\s|)]+", text)
    for url in dict.fromkeys(links):
        low = url.lower()
        if "linkedin.com/in/" in low and "linkedin" not in out:
            out["linkedin"] = url
        elif "github.com/" in low and "github" not in out:
            out["github"] = url
    return out


def merge_seed(paths: HubPaths, seed: dict[str, str]) -> list[str]:
    """Add seed values for fields not set yet; returns the keys added."""
    prof = load(paths)
    added = [k for k, v in seed.items() if k in FIELDS and v and not prof.get(k)]
    for k in added:
        prof[k] = seed[k]
    if added:
        save(paths, prof)
    return added


def missing(prof: dict[str, Any]) -> list[str]:
    wanted = ("name", "email", "phone", "location", "linkedin", "authorized", "rate")
    return [k for k in wanted if not prof.get(k)]
