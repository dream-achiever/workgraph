# SPDX-License-Identifier: Apache-2.0
"""Find the employer's own application form for a lead (ADR-0085).

Job boards link to their own page, which links to the employer, which links
to the form. This module skips the middle pages, in this order:

1. the lead's URL is already an application form (an ATS such as Greenhouse,
   Lever, Ashby, Workable, or a Google Form), or the lead came from the
   company's own board (``greenhouse:okta``): its page is the form;
2. the post's text links one (``plain`` keeps link targets visible), except
   a request form for interview accommodations;
3. the company has a public Greenhouse, Lever or Ashby board (their
   documented public APIs) with a job of the same title;
4. the board's own redirect link (``/go/``, ``/apply``) ends on the employer.

Nothing found means the lead keeps its board page and says so. Only public
GET/HEAD requests go out, through the study SSRF guard; a site that
challenges scripts (a bot check) is left alone, never worked around.
Results live in ``apply-links.json`` (company boards for 7 days).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads.fetch import UA, Fetch
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import now_iso, read_obj, write_obj
from workgraph.agents.context import HubPaths
from workgraph.agents.study import feeds

BOARD_DAYS = 7
NOT_FOUND = "no direct form found, not even by web search; the board's page"
MAX_SLUGS = 5  # board-name guesses per company (each is one request per ATS)

# (kind, URL pattern, label). Group "slug" and "job" when the form can be read.
ATS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "greenhouse",
        re.compile(
            r"https?://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?"
            r"(?P<slug>[\w-]+)/jobs/(?P<job>\d+)",
            re.I,
        ),
        "Greenhouse",
    ),
    (
        "lever",
        re.compile(
            r"https?://jobs(?:\.eu)?\.lever\.co/(?P<slug>[\w.-]+)/(?P<job>[0-9a-f-]{36})",
            re.I,
        ),
        "Lever",
    ),
    (
        "ashby",
        re.compile(
            r"https?://jobs\.ashbyhq\.com/(?P<slug>[\w.%-]+)/(?P<job>[0-9a-f-]{36})",
            re.I,
        ),
        "Ashby",
    ),
    (
        "workable",
        re.compile(
            r"https?://apply\.workable\.com/(?P<slug>[\w-]+)/j/(?P<job>[0-9A-F]+)",
            re.I,
        ),
        "Workable",
    ),
    (
        "smartrecruiters",
        re.compile(r"https?://jobs\.smartrecruiters\.com/[\w-]+/\d+[\w-]*", re.I),
        "SmartRecruiters",
    ),
    (
        "google-form",
        re.compile(
            r"https?://(?:docs\.google\.com/forms/d/[\w-]+(?:/[\w-]+)?|forms\.gle/\w+)",
            re.I,
        ),
        "Google Form",
    ),
    (
        "recruitee",
        re.compile(r"https?://[\w-]+\.recruitee\.com/o/[\w-]+", re.I),
        "Recruitee",
    ),
    ("breezy", re.compile(r"https?://[\w-]+\.breezy\.hr/p/[\w-]+", re.I), "Breezy"),
]
LABEL = {k: label for k, _, label in ATS} | {"employer": "employer site"}
_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_BOARD_HOSTS = (
    "himalayas.app",
    "remotive.com",
    "remoteok.com",
    "weworkremotely.com",
    "workingnomads.com",
    "jobicy.com",
    "news.ycombinator.com",
    "linkedin.com",
    "indeed.com",
)


@dataclass
class ApplyLink:
    url: str  # the form (or the board page when nothing better was found)
    kind: str  # an ATS kind, "employer", or "board"
    how: str  # why we believe it, shown on the page
    slug: str = ""
    job: str = ""
    checked: str = ""
    where: str = ""  # the location the employer's own board gives the job

    @property
    def direct(self) -> bool:
        return self.kind != "board"

    def label(self) -> str:
        return LABEL.get(self.kind, self.kind)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, raw: Any) -> ApplyLink | None:
        if not isinstance(raw, dict) or not raw.get("url"):
            return None
        known = {k: str(v) for k, v in raw.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def links_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "apply-links.json"


def boards_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "company-boards.json"


# ------------------------------------------------------------------- shapes


def _clean(url: str) -> str:
    url = url.rstrip(".,;:!?)]}>'\"")
    parts = urllib.parse.urlsplit(url)
    query = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query)
        if not re.match(r"(utm_|ref$|source$|src$|gh_src$|lever-source)", k)
    ]
    return urllib.parse.urlunsplit(
        parts._replace(query=urllib.parse.urlencode(query), fragment="")
    )


def form_url(kind: str, url: str, slug: str = "", job: str = "") -> str:
    """The page with the form itself (not the description) where one exists."""
    if kind == "lever" and slug and job:
        return f"https://jobs.lever.co/{slug}/{job}/apply"
    if kind == "ashby" and slug and job:
        return f"https://jobs.ashbyhq.com/{slug}/{job}/application"
    if kind == "workable" and slug and job:
        return f"https://apply.workable.com/{slug}/j/{job}/apply/"
    return url


def match_form(url: str) -> ApplyLink | None:
    for kind, rx, _ in ATS:
        m = rx.search(url)
        if m:
            g = m.groupdict()
            slug, job = g.get("slug") or "", g.get("job") or ""
            clean = _clean(m.group(0))
            return ApplyLink(form_url(kind, clean, slug, job), kind, "", slug, job)
    return None


# Words just before a form link that make it something other than the
# application (Okta links an accommodation request form in every post).
_NOT_APPLY = re.compile(r"(?i)accommodat\w*|disabilit\w*|reasonable adjust\w*")
_GH_JID = re.compile(r"[?&]gh_jid=(\d+)")
OWN_BOARDS = ("greenhouse", "lever", "ashby")  # sources.py kinds with a form


def from_text(text: str) -> ApplyLink | None:
    """The first application-form link in the post (forms before job pages),
    skipping a form the sentence before it names as something else."""
    text, last = text or "", 0
    for m in _URL.finditer(text):
        before = text[max(last, m.start() - 200) : m.start()]  # since the last link
        last = m.end()
        hit = match_form(m.group(0))
        if hit and not _NOT_APPLY.search(before):
            hit.how = "linked in the post"
            return hit
    return None


def from_own_board(lead: Lead) -> ApplyLink | None:
    """A lead read from the company's own board (source ``greenhouse:okta``):
    its page is the application (Greenhouse sends its form to that page)."""
    kind, _, slug = lead.source.partition(":")
    if kind not in OWN_BOARDS or not slug or not lead.url:
        return None
    m = _GH_JID.search(lead.url)
    return ApplyLink(
        lead.url,
        kind,
        f"the job's page on {lead.company or slug}'s own board",
        slug,
        m.group(1) if m else "",
        where=lead.location,
    )


# --------------------------------------------------------- company boards

_STOP = set(
    [
        "inc",
        "llc",
        "ltd",
        "limited",
        "gmbh",
        "corp",
        "corporation",
        "co",
        "the",
        "technologies",
        "technology",
        "labs",
        "ai",
        "io",
        "hq",
        "group",
        "pvt",
    ]
)


def slugs(company: str, board_url: str = "") -> list[str]:
    """Board-name guesses: "Invisible Technologies" -> invisibletechnologies,
    invisible-technologies, invisible, invisibletech; plus the slug the job
    board itself uses for the company."""
    words = re.findall(r"[a-z0-9]+", company.lower())
    core = [w for w in words if w not in _STOP] or words
    out = ["".join(words), "-".join(words), "".join(core), "-".join(core)]
    if core:
        out.append(core[0])
        if len(words) > len(core):
            out.append(core[0] + "tech")
    m = re.search(r"/companies/([\w-]+)/", board_url)
    if m:  # the board's own name for the company is the best guess
        out = [m.group(1), m.group(1).replace("-", ""), *out]
    return [s for s in dict.fromkeys(out) if 2 <= len(s) <= 60][:MAX_SLUGS]


def _norm_title(title: str) -> str:
    # drop brackets and a " - Remote | $85/hr" tail (spaced dashes only, so
    # "full-stack" stays); \u2013/\u2014 are the en and em dash
    t = re.sub(r"\(.*?\)|\[.*?\]|\s[|\u2013\u2014-]\s.*$", " ", title.lower())
    t = re.sub(r"\b(remote|contract|freelance|part[- ]time|full[- ]time)\b", " ", t)
    return " ".join(re.findall(r"[a-z0-9+#]+", t))


def _brackets(title: str) -> set[str]:
    return set(
        re.findall(r"[a-z0-9+#]+", " ".join(re.findall(r"\((.*?)\)", title.lower())))
    )


def same_title(a: str, b: str) -> bool:
    x, y = _norm_title(a), _norm_title(b)
    if not x or not y:
        return False
    ba, bb = _brackets(a), _brackets(b)
    if ba and bb and not ba & bb:
        return False  # "Software Engineer (L2)" is not "... (DevOps Observability)"
    if x == y:
        return True
    sx, sy = set(x.split()), set(y.split())
    return len(sx & sy) / len(sx | sy) >= 0.8


def board_jobs(kind: str, slug: str, fetch: Fetch) -> list[dict[str, str]]:
    """[{title, url, job}] from a public ATS board; raises when there is none."""
    if kind == "greenhouse":
        data = json.loads(
            fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
        )
        return [
            {"title": str(j.get("title", "")), "url": str(j.get("absolute_url", "")),
             "job": str(j.get("id", "")),
             "where": str((j.get("location") or {}).get("name") or "")}
            for j in data.get("jobs") or []
        ]  # fmt: skip
    if kind == "lever":
        data = json.loads(fetch(f"https://api.lever.co/v0/postings/{slug}?mode=json"))
        return [
            {"title": str(j.get("text", "")), "url": str(j.get("hostedUrl", "")),
             "job": str(j.get("id", "")), "where": _lever_where(j)}
            for j in data if isinstance(j, dict)
        ]  # fmt: skip
    if kind == "ashby":
        data = json.loads(
            fetch(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        )
        return [
            {"title": str(j.get("title", "")), "url": str(j.get("jobUrl", "")),
             "job": str(j.get("id", "")), "where": _ashby_where(j)}
            for j in data.get("jobs") or []
        ]  # fmt: skip
    raise ValueError(kind)


def _lever_where(j: dict[str, Any]) -> str:
    cats = j.get("categories") or {}
    places = cats.get("allLocations") or [cats.get("location") or ""]
    loc = ", ".join(str(p) for p in places if p)
    wp = str(j.get("workplaceType") or "")
    return f"{loc} ({wp})" if wp and loc else loc or wp


def _ashby_where(j: dict[str, Any]) -> str:
    locs = [str(j.get("location") or "")] + [
        str(x.get("location") or "")
        for x in j.get("secondaryLocations") or []
        if isinstance(x, dict)
    ]
    loc = ", ".join(x for x in locs if x)
    wp = str(j.get("workplaceType") or ("Remote" if j.get("isRemote") else ""))
    return f"{loc} ({wp})" if wp and loc else loc or wp


def company_board(
    company: str, board_url: str, fetch: Fetch, known: dict[str, Any]
) -> tuple[str, str] | None:
    """(kind, slug) of the company's public board, remembered in ``known``."""
    key = company.strip().lower()
    hit = known.get(key)
    today = clock.today()
    if isinstance(hit, dict):
        with contextlib.suppress(ValueError, TypeError):
            if (
                today - dt.date.fromisoformat(str(hit.get("checked")))
            ).days < BOARD_DAYS:
                return (hit["kind"], hit["slug"]) if hit.get("kind") else None
    found: tuple[str, str] | None = None
    verified = False
    for slug in slugs(company, board_url):
        for kind in ("greenhouse", "ashby", "lever"):
            try:
                if not board_jobs(kind, slug, fetch) and kind == "ashby":
                    continue  # ashby answers 200 + [] for any name
            except (OSError, ValueError):
                continue
            if kind == "greenhouse":
                verified = greenhouse_is(company, slug, fetch)
                if not verified:
                    continue  # another company's board with a similar name
            found = (kind, slug)
            break
        if found:
            break
    known[key] = {
        "kind": found[0] if found else "",
        "slug": found[1] if found else "",
        "verified": verified,
        "checked": today.isoformat(),
    }
    return found


def greenhouse_is(company: str, slug: str, fetch: Fetch) -> bool:
    """A Greenhouse board names its company: it must share the company's
    first real word ("Invisible Technologies" ~ "Invisible General ...")."""
    try:
        name = str(
            json.loads(fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}")).get(
                "name", ""
            )
        )
    except (OSError, ValueError, AttributeError):
        return False
    words = [w for w in re.findall(r"[a-z0-9]+", company.lower()) if w not in _STOP]
    return bool(words) and words[0] in re.findall(r"[a-z0-9]+", name.lower())


def from_company(lead: Lead, fetch: Fetch, known: dict[str, Any]) -> ApplyLink | None:
    board = company_board(lead.company, lead.url, fetch, known)
    if not board:
        return None
    kind, slug = board
    try:
        jobs = board_jobs(kind, slug, fetch)
    except (OSError, ValueError):
        return None
    hits = [j for j in jobs if same_title(lead.title, j["title"]) and j["url"]]
    if not hits:
        return None
    entry = known.get(lead.company.strip().lower())
    if isinstance(entry, dict):
        entry["verified"] = True  # a real match proves the board
    # the same title in several places: the one where the job board said
    words = set(re.findall(r"[a-z]{3,}", lead.location.lower())) - {"remote"}
    j = max(
        hits,
        key=lambda h: len(
            words & set(re.findall(r"[a-z]{3,}", h.get("where", "").lower()))
        ),
    )
    return ApplyLink(
        form_url(kind, _clean(j["url"]), slug, j["job"]),
        kind,
        f"same title on {lead.company}'s {LABEL[kind]} board",
        slug,
        j["job"],
        where=j.get("where", ""),
    )


# ---------------------------------------------------------------- redirects


def final_url(url: str, opener: Callable[..., Any] | None = None) -> str:
    """Where a board's redirect link ends (HEAD, guarded); "" when unsure."""
    try:
        feeds.public_url(url)
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
        with (opener or feeds._OPENER.open)(req, timeout=15) as resp:
            return str(resp.geturl())
    except (OSError, ValueError):
        return ""


def from_redirect(
    lead: Lead, resolve: Callable[[str], str] = final_url
) -> ApplyLink | None:
    if not re.search(r"/(go|apply|redirect|out)(/|\?|$)", lead.url):
        return None
    end = resolve(lead.url)
    host = urllib.parse.urlsplit(end).hostname or ""
    if not end or any(host.endswith(b) for b in _BOARD_HOSTS):
        return None
    hit = match_form(end)
    if hit:
        hit.how = "the board's apply link leads here"
        return hit
    return ApplyLink(_clean(end), "employer", "the board's apply link leads here")


# -------------------------------------------------------------------- main


def resolve_one(
    lead: Lead,
    fetch: Fetch,
    known: dict[str, Any],
    resolve: Callable[[str], str] = final_url,
) -> ApplyLink:
    """Every step for one lead (tests and `leads resolve <id>`)."""
    return (
        _free(lead)
        or from_company(lead, fetch, known)
        or from_redirect(lead, resolve)
        or _board(lead)
    )


def _free(lead: Lead) -> ApplyLink | None:
    """Steps that need no request: the lead's own URL, then its text."""
    own = match_form(lead.url)
    if own:
        own.how = "the job board links the form"
        if lead.source.partition(":")[0] in OWN_BOARDS:
            own.where = lead.location
        return own
    return from_own_board(lead) or from_text(lead.text)


def _board(lead: Lead) -> ApplyLink:
    return ApplyLink(lead.url, "board", "no direct form found; the board's page")


def resolve_many(
    paths: HubPaths,
    leads: list[Lead],
    fetch: Fetch,
    resolve: Callable[[str], str] = final_url,
    refresh: bool = False,
    searcher: Callable[[list[Lead]], dict[str, ApplyLink]] | None = None,
) -> dict[str, ApplyLink]:
    """Resolve and save links for ``leads`` (known ones are kept unless refresh;
    with a ``searcher``, board-only ones not searched yet are tried again).

    Free steps first; then one board lookup per company still open (in turn,
    so a board API sees a few calls); then the redirects in parallel."""
    saved = load(paths)
    known = read_obj(boards_path(paths))
    todo = [
        x
        for x in leads
        if refresh
        or x.id not in saved
        or (
            searcher
            and saved[x.id].kind == "board"
            and NOT_FOUND not in saved[x.id].how
        )
    ]
    found: dict[str, ApplyLink] = {}
    for x in todo:
        hit = _free(x)
        if hit:
            found[x.id] = hit
    for x in todo:
        if x.id not in found and x.company:
            with contextlib.suppress(OSError, ValueError):
                hit = from_company(x, fetch, known)
                if hit:
                    found[x.id] = hit
    rest = [x for x in todo if x.id not in found]
    with ThreadPoolExecutor(max_workers=6) as pool:
        ends = list(pool.map(lambda x: from_redirect(x, resolve), rest))
    for x, hit in zip(rest, ends, strict=True):
        if hit:
            found[x.id] = hit
    rest = [x for x in rest if x.id not in found]
    if searcher and rest:
        found.update(searcher(rest))
    for x in rest:
        if x.id not in found:  # not searched to the end: tried again next run
            found[x.id] = _board(x)
    stamp = now_iso()
    for lead_id, link in found.items():
        link.checked = stamp
        saved[lead_id] = link
    write_obj(links_path(paths), {k: v.to_json() for k, v in saved.items()})
    write_obj(boards_path(paths), known)
    return {x.id: saved[x.id] for x in leads if x.id in saved}


def discovered(paths: HubPaths) -> list[str]:
    """Company boards found while resolving ("greenhouse:slug"); the daily run
    reads them as sources, so their jobs arrive with a direct form."""
    return sorted(
        {
            f"{v['kind']}:{v['slug']}"
            for v in read_obj(boards_path(paths)).values()
            if isinstance(v, dict) and v.get("kind") and v.get("verified")
        }
    )


def load(paths: HubPaths) -> dict[str, ApplyLink]:
    out = {}
    for k, v in read_obj(links_path(paths)).items():
        link = ApplyLink.from_json(v)
        if link:
            out[str(k)] = link
    return out
