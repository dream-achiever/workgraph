# SPDX-License-Identifier: Apache-2.0
"""Read a LinkedIn data export (ADR-0091).

LinkedIn offers individuals no API to read or write their own profile, and
scraping the site breaks its terms. Its "Get a copy of your data" export is
the supported route: a ZIP of CSV files (``Profile.csv``, ``Positions.csv``,
``Skills.csv``, ``Education.csv``, ``Certifications.csv``, ``Projects.csv``).
This module turns that ZIP (or its unpacked folder) into one plain dict and
finds the newest export in a folder such as ``~/Downloads``.

Only values the export states are kept; nothing is guessed.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from pathlib import Path
from typing import Any

_URL = re.compile(r"https?://[^\s,\]\[\"']+")
# LinkedIn names its exports Basic_/Complete_LinkedInDataExport_<date>.zip;
# a browser may add " (1)" on a second download. Nothing else is picked up.
_EXPORT_NAME = re.compile(r"^(Basic|Complete)_LinkedInDataExport_[\w .()-]*\.zip$")
_MONTHS = {
    m: i
    for i, m in enumerate(
        (
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
        ),
        start=1,
    )
}


def _rows(text: str, must_have: str) -> list[dict[str, str]]:
    """CSV rows under the first line that names ``must_have`` (some export
    files start with notes before the header)."""
    lines = text.lstrip("﻿").splitlines()
    start = next((i for i, ln in enumerate(lines) if must_have in ln), None)
    if start is None:
        return []
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])))
    out = []
    for row in reader:
        out.append(
            {
                str(k).strip(): " ".join(str(v or "").split())
                for k, v in row.items()
                if k
            }
        )
    return out


def _files(source: Path) -> dict[str, str]:
    """``{lower-case file name: text}`` for the CSV files of a ZIP or folder."""
    out: dict[str, str] = {}
    if source.is_dir():
        for f in source.rglob("*.csv"):
            out[f.name.lower()] = f.read_text("utf-8", errors="replace")
        return out
    with zipfile.ZipFile(source) as zf:
        for name in zf.namelist():
            if name.lower().endswith(".csv"):
                out[Path(name).name.lower()] = zf.read(name).decode("utf-8", "replace")
    return out


def date_key(text: str) -> tuple[int, int]:
    """``"Jan 2020"`` / ``"2020"`` -> (2020, 1); empty (still there) sorts last."""
    parts = text.lower().split()
    year = next((int(p) for p in parts if p.isdigit() and len(p) == 4), 0)
    month = next((_MONTHS[p[:3]] for p in parts if p[:3] in _MONTHS), 0)
    return (year or 9999, month) if text.strip() else (9999, 13)


def parse(source: Path) -> dict[str, Any]:
    """The facts of one export. Raises ``ValueError`` when it is not one."""
    try:
        files = _files(source)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError(f"{source}: not a LinkedIn export ({exc})") from None
    if "profile.csv" not in files:
        raise ValueError(f"{source}: no Profile.csv; is this a LinkedIn data export?")
    prof = (_rows(files["profile.csv"], "First Name") or [{}])[0]
    name = " ".join(
        x for x in (prof.get("First Name", ""), prof.get("Last Name", "")) if x
    )
    positions = [
        {
            "company": r.get("Company Name", ""),
            "title": r.get("Title", ""),
            "description": r.get("Description", ""),
            "location": r.get("Location", ""),
            "start": r.get("Started On", ""),
            "end": r.get("Finished On", ""),
        }
        for r in _rows(files.get("positions.csv", ""), "Company Name")
        if r.get("Company Name") or r.get("Title")
    ]
    positions.sort(
        key=lambda p: (date_key(p["end"]), date_key(p["start"])), reverse=True
    )
    skills = [
        r["Name"] for r in _rows(files.get("skills.csv", ""), "Name") if r.get("Name")
    ]
    education = [
        {
            "school": r.get("School Name", ""),
            "degree": r.get("Degree Name", ""),
            "start": r.get("Start Date", ""),
            "end": r.get("End Date", ""),
        }
        for r in _rows(files.get("education.csv", ""), "School Name")
        if r.get("School Name")
    ]
    certs = [
        {
            "name": r.get("Name", ""),
            "authority": r.get("Authority", ""),
            "url": r.get("Url", ""),
        }
        for r in _rows(files.get("certifications.csv", ""), "Authority")
        if r.get("Name")
    ]
    projects = [
        {
            "title": r.get("Title", ""),
            "description": r.get("Description", ""),
            "url": r.get("Url", ""),
        }
        for r in _rows(files.get("projects.csv", ""), "Title")
        if r.get("Title")
    ]
    return {
        "name": name,
        "headline": prof.get("Headline", ""),
        "summary": prof.get("Summary", ""),
        "location": prof.get("Geo Location", ""),
        "websites": _URL.findall(prof.get("Websites", "")),
        "positions": positions,
        "skills": list(dict.fromkeys(skills)),
        "education": education,
        "certifications": certs,
        "projects": projects,
    }


def newest_export(folder: Path) -> Path | None:
    """The newest LinkedIn export ZIP in ``folder`` (by LinkedIn's own file
    name), or ``None``."""
    if not folder.is_dir():
        return None
    found = [
        f for f in folder.glob("*.zip") if _EXPORT_NAME.match(f.name) and f.is_file()
    ]
    return max(found, key=lambda f: f.stat().st_mtime) if found else None


def stamp(source: Path) -> str:
    """Identity of one export file: name, size and change time."""
    st = source.stat()
    when = dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
    return f"{source.name}|{st.st_size}|{when}"
