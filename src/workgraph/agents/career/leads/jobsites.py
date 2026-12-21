# SPDX-License-Identifier: Apache-2.0
"""Job sites that need your sign-in, and job boards in your bookmarks.

LinkedIn, Indeed, Glassdoor, Naukri and similar sites have no public API and
their terms forbid automated reading, so workgraph never fetches them. The
board instead links to a search on each (``jobsites.toml``), with your role,
remote and the newest-first date filter the site offers, to open in your own
signed-in browser (setting ``site_links``).

Bookmarks (read-only, the profile in ``chrome_profile``) add two things:
job sites from the list that you bookmarked, and company job boards on a
public ATS (Greenhouse, Lever, Ashby) that become lead sources (setting
``bookmark_boards``).
"""

from __future__ import annotations

import re
import tomllib
import urllib.parse
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.hub import feature_hooks

MAX_QUERIES = 6
DEFAULT_QUERY = "software engineer"
DAY_SECONDS = 86400


@dataclass
class Site:
    name: str
    label: str
    hosts: list[str]
    search: str = ""
    page: str = ""
    newest: str = ""
    note: str = ""
    show: str = "always"


@dataclass
class SiteLinks:
    """One job site's row on the board."""

    site: Site
    links: list[tuple[str, str]] = field(default_factory=list)  # (text, url)
    newest: str = ""
    bookmarked: int = 0  # how many of your bookmarks are on this site


def builtin() -> list[Site]:
    text = (
        files("workgraph.agents.career.leads")
        .joinpath("jobsites.toml")
        .read_text("utf-8")
    )
    return [
        Site(
            name=str(s["name"]),
            label=str(s.get("label") or s["name"]),
            hosts=[str(h).lower() for h in s.get("hosts", [])],
            search=str(s.get("search") or ""),
            page=str(s.get("page") or ""),
            newest=str(s.get("newest") or ""),
            note=str(s.get("note") or ""),
            show=str(s.get("show") or "always"),
        )
        for s in tomllib.loads(text).get("site", [])
    ]


def queries(cfg: cfgmod.LeadsConfig) -> list[str]:
    """The role searches: ``site_queries``, else your boost words, else a
    plain software engineer search."""
    words = cfg.site_queries or cfg.include or [DEFAULT_QUERY]
    return list(dict.fromkeys(w.strip() for w in words if w.strip()))[:MAX_QUERIES]


def _slug(q: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", q.lower()).strip("-")


def _host_of(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def on_site(host: str, site: Site) -> bool:
    return any(host == h or host.endswith("." + h) for h in site.hosts)


def fill(template: str, q: str, cfg: cfgmod.LeadsConfig) -> str:
    seconds = cfg.fresh_minutes * 60 if cfg.fresh_minutes else DAY_SECONDS
    return template.format(
        q=urllib.parse.quote(q),
        slug=_slug(q),
        where=urllib.parse.quote(cfg.country or "Worldwide"),
        seconds=seconds,
    )


def newest_text(site: Site, cfg: cfgmod.LeadsConfig) -> str:
    if "{minutes}" in site.newest and not cfg.fresh_minutes:
        return site.newest.replace("{minutes} min", "24 h")
    return site.newest.replace("{minutes}", str(cfg.fresh_minutes))


def links(
    cfg: cfgmod.LeadsConfig,
    bookmarked: dict[str, int] | None = None,
    sites: list[Site] | None = None,
) -> list[SiteLinks]:
    """The board's job-site rows: every "always" site, and "bookmarked" sites
    you bookmarked (``bookmarked``: site name -> bookmark count)."""
    marks = bookmarked or {}
    out: list[SiteLinks] = []
    for site in builtin() if sites is None else sites:
        if site.show == "bookmarked" and not marks.get(site.name):
            continue
        row = SiteLinks(site, newest=newest_text(site, cfg))
        row.bookmarked = marks.get(site.name, 0)
        if site.search and "{q}" in site.search:
            row.links = [(q, fill(site.search, q, cfg)) for q in queries(cfg)]
        elif site.search:
            row.links = [(site.label, fill(site.search, "", cfg))]
        elif site.page:
            row.links = [(site.label, site.page)]
        out.append(row)
    return out


# --------------------------------------------------------------- bookmarks

_BOARD_URL = (
    (re.compile(r"^(?:job-)?boards(?:\.eu)?\.greenhouse\.io$"), "greenhouse"),
    (re.compile(r"^jobs(?:\.eu)?\.lever\.co$"), "lever"),
    (re.compile(r"^jobs\.ashbyhq\.com$"), "ashby"),
)
_TOKEN = re.compile(r"^[A-Za-z0-9._-]{2,60}$")
_NOT_BOARD = {"embed", "v1", "api", "jobs", "job_app", "include"}


def board_of(url: str) -> str:
    """``greenhouse:<board>`` (or lever/ashby) for a company board URL, else ""."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    for pattern, kind in _BOARD_URL:
        if pattern.match(host):
            token = next((p for p in parts.path.split("/") if p), "")
            if kind == "greenhouse" and token in ("embed", ""):
                q = urllib.parse.parse_qs(parts.query)
                token = (q.get("for") or [""])[0]
            if _TOKEN.match(token) and token.lower() not in _NOT_BOARD:
                return f"{kind}:{token.lower()}"
    return ""


def bookmark_rows(home: Path, profile: str) -> list[dict[str, Any]]:
    """Every bookmark of one browser profile (an email or a folder); [] when
    no profile is set: never all profiles, they may be other accounts."""
    if not profile:
        return []
    bm = feature_hooks.load("study.bookmarks")
    sites_bookmarks = feature_hooks.load("study.sites_bookmarks")

    rows: list[dict[str, Any]] = []
    for _browser, path in sites_bookmarks.files(home, profile):
        rows += bm.read_rows(path)
    return rows


def scan(
    rows: list[dict[str, Any]], sites: list[Site] | None = None
) -> tuple[list[str], dict[str, int]]:
    """``(company boards, site name -> bookmark count)`` from bookmark rows."""
    known = builtin() if sites is None else sites
    boards: list[str] = []
    marks: dict[str, int] = {}
    for row in rows:
        url = str(row.get("url") or "")
        board = board_of(url)
        if board and board not in boards:
            boards.append(board)
            continue
        host = _host_of(url)
        for site in known:
            if on_site(host, site):
                marks[site.name] = marks.get(site.name, 0) + 1
                break
    return boards, marks


def from_bookmarks(
    cfg: cfgmod.LeadsConfig, home: Path | None = None
) -> tuple[list[str], dict[str, int]]:
    """Company boards (only with ``bookmark_boards`` on) and bookmarked job
    sites of the ``chrome_profile`` profile."""
    rows = bookmark_rows(home or Path.home(), cfg.chrome_profile)
    boards, marks = scan(rows)
    return (boards if cfg.bookmark_boards else []), marks
