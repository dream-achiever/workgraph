# SPDX-License-Identifier: Apache-2.0
"""One adapter per public board API or feed; each turns a response into leads.

Adapters are listed by ``kind`` in ``KINDS``; the sources themselves are data
(``sources.toml``, built in, plus the developer's ``companies``). A new board
type is a new function here plus a row in the data file: nothing else
changes. A failing source never stops the others (``collect``).
"""

from __future__ import annotations

import json
import re
import tomllib
import urllib.error
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from importlib.resources import files
from typing import Any

from workgraph import featurelog
from workgraph.agents.career.leads import boards
from workgraph.agents.career.leads.fetch import Fetch
from workgraph.agents.career.leads.normalize import Lead, date_of, plain, stamp_of
from workgraph.agents.hub import feeds


@dataclass
class Source:
    name: str
    label: str
    kind: str
    url: str
    pages: int = 1
    ai: bool = False  # a company board that hires for AI
    terms: str = ""
    builtin: bool = True
    urls: list[str] = field(default_factory=list)  # several queries of one board
    # cheap and allowed to ask often: the frequent "just posted" run uses it
    fresh: bool = False
    bookmarked: bool = False  # a company board found in your browser bookmarks
    moved: bool = False  # a board known to have moved (boards.py), asked weekly

    def all_urls(self) -> list[str]:
        return self.urls or [self.url]


Adapter = Callable[[Source, Fetch], list[Lead]]


def _json(data: bytes) -> Any:
    return json.loads(data.decode("utf-8", errors="replace"))


def _list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        return [v.strip() for v in value.split(",") if v.strip()]
    return []


def _type_words(*values: Any) -> list[str]:
    """Posted employment type fields -> contract | part-time | full-time."""
    text = " ".join(
        " ".join(_list(v)) if isinstance(v, list) else str(v or "") for v in values
    )
    low = re.sub(r"[_\s]+", " ", text.lower())
    out = []
    if re.search(r"contract|freelance|temporary|temp\b|contractor", low):
        out.append("contract")
    if re.search(r"part ?-?time|parttime", low):
        out.append("part-time")
    if re.search(r"full ?-?time|fulltime|permanent", low):
        out.append("full-time")
    return out


def _int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


# ------------------------------------------------------------------ boards


def remotive(src: Source, fetch: Fetch) -> list[Lead]:
    data = _json(fetch(src.url))
    out = []
    for j in data.get("jobs") or []:
        out.append(
            Lead(
                source=src.name,
                label=src.label,
                url=str(j.get("url") or ""),
                title=str(j.get("title") or ""),
                company=str(j.get("company_name") or ""),
                posted=date_of(j.get("publication_date")),
                posted_at=stamp_of(j.get("publication_date")),
                location=str(j.get("candidate_required_location") or ""),
                types=_type_words(j.get("job_type")),
                pay=str(j.get("salary") or ""),
                text=plain(str(j.get("description") or "")),
                tags=[*_list(j.get("tags")), str(j.get("category") or "")],
            )
        )
    return out


def remoteok(src: Source, fetch: Fetch) -> list[Lead]:
    data = _json(fetch(src.url))
    out = []
    for j in data if isinstance(data, list) else []:
        if not isinstance(j, dict) or not j.get("position"):
            continue  # the first row is the legal notice
        lo, hi = _int(j.get("salary_min")), _int(j.get("salary_max"))
        pay = f"${lo:,}" + (f"-${hi:,}" if hi > lo else "") + "/year" if lo else ""
        tags = _list(j.get("tags"))
        out.append(
            Lead(
                source=src.name,
                label=src.label,
                url=str(j.get("url") or j.get("apply_url") or ""),
                title=str(j.get("position") or ""),
                company=str(j.get("company") or ""),
                posted=date_of(j.get("date") or j.get("epoch")),
                posted_at=stamp_of(j.get("date") or j.get("epoch")),
                location=str(j.get("location") or ""),
                types=_type_words(tags),
                pay=pay,
                text=plain(str(j.get("description") or "")),
                tags=tags,
            )
        )
    return out


def himalayas(src: Source, fetch: Fetch) -> list[Lead]:
    out: list[Lead] = []
    cursor = ""
    for _ in range(max(1, src.pages)):
        url = src.url + (
            ("&" if "?" in src.url else "?") + "cursor=" + urllib.parse.quote(cursor)
            if cursor
            else ""
        )
        data = _json(fetch(url))
        for j in data.get("jobs") or []:
            lo, hi = j.get("minSalary"), j.get("maxSalary")
            period = str(j.get("salaryPeriod") or "")
            pay = ""
            if lo:
                pay = (
                    f"{j.get('currency') or ''} {lo}"
                    + (f"-{hi}" if hi and hi != lo else "")
                    + (f"/{period}" if period else "")
                )
            offsets = [
                float(x)
                for x in j.get("timezoneRestrictions") or []
                if isinstance(x, (int, float))
            ]
            out.append(
                Lead(
                    source=src.name,
                    label=src.label,
                    url=str(j.get("applicationLink") or j.get("guid") or ""),
                    title=str(j.get("title") or ""),
                    company=str(j.get("companyName") or ""),
                    posted=date_of(j.get("pubDate")),
                    posted_at=stamp_of(j.get("pubDate")),
                    location=", ".join(_list(j.get("locationRestrictions")))
                    or "Worldwide",
                    types=_type_words(j.get("employmentType")),
                    pay=pay.strip(),
                    text=plain(str(j.get("description") or j.get("excerpt") or "")),
                    tz_offsets=offsets,
                    tags=_list(j.get("categories")),
                )
            )
        cursor = str(data.get("nextCursor") or "")
        if not cursor:
            break
    return out


def jobicy(src: Source, fetch: Fetch) -> list[Lead]:
    data = _json(fetch(src.url))
    out = []
    for j in data.get("jobs") or []:
        lo, hi = (
            j.get("salaryMin") or j.get("annualSalaryMin"),
            j.get("salaryMax") or j.get("annualSalaryMax"),
        )
        pay = ""
        if lo:
            per = str(j.get("salaryPeriod") or "year")
            pay = (
                f"{j.get('salaryCurrency') or ''} {lo}"
                + (f"-{hi}" if hi else "")
                + f"/{per}"
            )
        out.append(
            Lead(
                source=src.name,
                label=src.label,
                url=str(j.get("url") or ""),
                title=str(j.get("jobTitle") or ""),
                company=str(j.get("companyName") or ""),
                posted=date_of(j.get("pubDate")),
                posted_at=stamp_of(j.get("pubDate")),
                location=str(j.get("jobGeo") or ""),
                types=_type_words(j.get("jobType")),
                pay=pay.strip(),
                text=plain(str(j.get("jobDescription") or j.get("jobExcerpt") or "")),
                tags=_list(j.get("jobIndustry")),
            )
        )
    return out


def workingnomads(src: Source, fetch: Fetch) -> list[Lead]:
    data = _json(fetch(src.url))
    out = []
    for j in data if isinstance(data, list) else []:
        tags = _list(j.get("tags"))
        out.append(
            Lead(
                source=src.name,
                label=src.label,
                url=str(j.get("url") or ""),
                title=str(j.get("title") or ""),
                company=str(j.get("company_name") or ""),
                posted=date_of(j.get("pub_date")),
                posted_at=stamp_of(j.get("pub_date")),
                location=str(j.get("location") or ""),
                types=_type_words(tags),
                text=plain(str(j.get("description") or "")),
                tags=[*tags, str(j.get("category_name") or "")],
            )
        )
    return out


def rss(src: Source, fetch: Fetch) -> list[Lead]:
    """RSS 2.0 job feeds; ``Company: Title`` titles and ``<region>``/``<type>``."""
    root = feeds.safe_xml(fetch(src.url))
    out = []
    for el in root.iter():
        if feeds._local(el.tag) != "item":
            continue
        raw_title = " ".join(feeds._text(feeds._child(el, "title")).split())
        link = feeds._text(feeds._child(el, "link")) or feeds._text(
            feeds._child(el, "guid")
        )
        if not raw_title or not link.startswith(("https://", "http://")):
            continue
        company, sep, title = raw_title.partition(": ")
        if not sep:
            company, title = "", raw_title
        pub = feeds._text(feeds._child(el, "pubdate", "date"))
        posted = feeds.parse_date(pub)
        out.append(
            Lead(
                source=src.name,
                label=src.label,
                url=link,
                title=title,
                company=company,
                posted=posted.isoformat() if posted else "",
                posted_at=stamp_of(pub),
                location=feeds._text(feeds._child(el, "region")),
                types=_type_words(feeds._text(feeds._child(el, "type"))),
                text=plain(feeds._text(feeds._child(el, "description"))),
                tags=[feeds._text(feeds._child(el, "category"))],
            )
        )
    return out


# ------------------------------------------------------------ Odoo job pages

_ODOO_CARD = re.compile(r'<a href="(/jobs/detail/[^"#?]+)"[^>]*>(.*?)</a>', re.S)
_ODOO_TITLE = re.compile(r"<h\d[^>]*>(.*?)</h\d>", re.S)
_ODOO_DATE = re.compile(r"(\d{2})/(\d{2})/(\d{4})")
AI_COMPANY = "ai-company"  # tag: the source is a company that sells AI work


def odoo(src: Source, fetch: Fetch) -> list[Lead]:
    """A company's public Odoo ``/jobs`` page: one card per open post.

    Odoo is a common open-source website builder; its jobs page is plain HTML
    meant for job seekers (read only when robots.txt allows it)."""
    parts = urllib.parse.urlsplit(src.url)
    base = f"{parts.scheme}://{parts.netloc}"
    page = fetch(src.url).decode("utf-8", errors="replace")
    out, seen = [], set()
    for href, card in _ODOO_CARD.findall(page):
        head = _ODOO_TITLE.search(card)
        title = plain(head.group(1)) if head else ""
        if not title or href in seen:
            continue
        seen.add(href)
        addr = re.search(r'itemprop="streetAddress"[^>]*>(.*?)</span>', card, re.S)
        place = (
            ", ".join(
                x.strip() for x in re.split(r"<br\s*/?>", addr.group(1)) if x.strip()
            )
            if addr
            else ""
        )
        m = _ODOO_DATE.search(card)
        posted = f"{m.group(3)}-{m.group(1)}-{m.group(2)}" if m else ""
        out.append(
            Lead(
                source=src.name,
                label=src.label,
                url=base + href,
                title=title,
                company=src.label,
                posted=posted,
                location=plain(place),
                tags=[AI_COMPANY] if src.ai else [],
            )
        )
    return out


# ------------------------------------------------------- Hacker News threads

_HN_ITEM = "https://news.ycombinator.com/item?id="
_HN_COMMENTS = (
    "https://hn.algolia.com/api/v1/search?tags=comment,story_{id}&hitsPerPage=1000"
)
_THREADS = re.compile(r"who is hiring|freelancer\? seeking freelancer", re.I)


def _hn_head(comment_html: str) -> str:
    first = re.split(r"(?i)<p>|\n", comment_html, maxsplit=1)[0]
    return plain(first, 300)


def hn(src: Source, fetch: Fetch) -> list[Lead]:
    """Top-level posts in the latest 'Who is hiring?' (REMOTE ones) and
    'Freelancer? Seeking freelancer?' (SEEKING FREELANCER ones) threads."""
    stories = _json(fetch(src.url)).get("hits") or []
    latest: dict[str, dict[str, Any]] = {}
    for s in stories:
        title = str(s.get("title") or "")
        m = _THREADS.search(title)
        if m and m.group(0).lower() not in latest:
            latest[m.group(0).lower()] = s
    out = []
    for kind, story in latest.items():
        sid = str(story.get("objectID") or "")
        if not sid.isdigit():
            continue
        hits = _json(fetch(_HN_COMMENTS.format(id=sid))).get("hits") or []
        for c in hits:
            if str(c.get("parent_id")) != sid:
                continue  # replies, not posts
            body = str(c.get("comment_text") or "")
            head = _hn_head(body)
            text = plain(body)
            if "freelancer" in kind:
                if not re.match(r"(?i)\s*seeking freelancer", text):
                    continue
                head = re.sub(r"(?i)^\s*seeking freelancer[\s:|,-]*", "", head)
                types = ["contract"]
            else:
                if not re.search(r"\bREMOTE\b", head + " " + text[:400]):
                    continue
                types = _type_words(head)
            parts = [
                p.strip()
                for p in head.split("|")
                if p.strip()
                and not re.match(r"(?i)\s*(location|rate|budget|contact|email)\s*:", p)
            ]
            company = parts[0] if parts else head[:60]
            title = next(
                (
                    p
                    for p in parts[1:]
                    if not re.search(r"(?i)remote|onsite|hybrid|\$|https?://", p)
                ),
                head[:120],
            )
            location = " | ".join(
                p for p in parts if re.search(r"(?i)remote|onsite|hybrid", p)
            )
            out.append(
                Lead(
                    source=src.name,
                    label=src.label,
                    url=_HN_ITEM + str(c.get("objectID")),
                    title=title[:160],
                    company=company[:80],
                    posted=date_of(c.get("created_at")),
                    posted_at=stamp_of(c.get("created_at")),
                    location=location or "REMOTE",
                    types=types,
                    text=text,
                )
            )
    return out


# ------------------------------------------------------------ company boards


def greenhouse(src: Source, fetch: Fetch) -> list[Lead]:
    board = src.url
    data = _json(
        fetch(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
    )
    out = []
    for j in data.get("jobs") or []:
        meta = " ".join(
            f"({m.get('value')})"
            for m in j.get("metadata") or []
            if isinstance(m, dict)
            and isinstance(m.get("value"), str)
            and re.search(
                r"(?i)location type|workplace|remote", str(m.get("name") or "")
            )
        )
        location = str((j.get("location") or {}).get("name") or "")
        text = plain(str(j.get("content") or ""))
        out.append(
            Lead(
                source=src.name,
                label=src.label,
                url=str(j.get("absolute_url") or ""),
                title=str(j.get("title") or ""),
                company=str(j.get("company_name") or src.label),
                posted=date_of(j.get("first_published") or j.get("updated_at")),
                posted_at=stamp_of(j.get("first_published") or j.get("updated_at")),
                location=f"{location} {meta}".strip(),
                types=_type_words(j.get("title"), meta),
                text=text,
            )
        )
    return out


def lever(src: Source, fetch: Fetch) -> list[Lead]:
    data = _json(fetch(f"https://api.lever.co/v0/postings/{src.url}?mode=json"))
    out = []
    for j in data if isinstance(data, list) else []:
        cats = j.get("categories") or {}
        all_loc = cats.get("allLocations") or []
        location = ", ".join(_list(all_loc)) or str(cats.get("location") or "")
        wp = str(j.get("workplaceType") or "")
        pay = ""
        sr = j.get("salaryRange") or {}
        if isinstance(sr, dict) and sr.get("min"):
            cur, per = sr.get("currency") or "", sr.get("interval") or ""
            pay = f"{cur} {sr.get('min')}-{sr.get('max')}/{per}".strip()
        out.append(
            Lead(
                source=src.name,
                label=src.label,
                url=str(j.get("hostedUrl") or ""),
                title=str(j.get("text") or ""),
                company=src.label,
                posted=date_of(j.get("createdAt")),
                posted_at=stamp_of(j.get("createdAt")),
                location=f"{location} ({wp})" if wp else location,
                types=_type_words(cats.get("commitment")),
                pay=pay,
                text=plain(str(j.get("descriptionPlain") or j.get("description") or ""))
                + " "
                + plain(
                    " ".join(
                        str(x.get("content") or "")
                        for x in j.get("lists") or []
                        if isinstance(x, dict)
                    ),
                    3000,
                ),
            )
        )
    return out


def ashby(src: Source, fetch: Fetch) -> list[Lead]:
    data = _json(
        fetch(
            f"https://api.ashbyhq.com/posting-api/job-board/{src.url}?includeCompensation=true"
        )
    )
    out = []
    for j in data.get("jobs") or []:
        if j.get("isListed") is False:
            continue
        locs = [str(j.get("location") or "")] + [
            str(x.get("location") or "")
            for x in j.get("secondaryLocations") or []
            if isinstance(x, dict)
        ]
        wp = str(j.get("workplaceType") or ("Remote" if j.get("isRemote") else ""))
        comp = j.get("compensation") or {}
        pay = (
            str(comp.get("compensationTierSummary") or "")
            if isinstance(comp, dict)
            else ""
        )
        out.append(
            Lead(
                source=src.name,
                label=src.label,
                url=str(j.get("jobUrl") or ""),
                title=str(j.get("title") or ""),
                company=src.label,
                posted=date_of(j.get("publishedAt")),
                posted_at=stamp_of(j.get("publishedAt")),
                location=", ".join(x for x in locs if x) + (f" ({wp})" if wp else ""),
                types=_type_words(j.get("employmentType")),
                pay=pay,
                text=plain(
                    str(j.get("descriptionPlain") or j.get("descriptionHtml") or "")
                ),
            )
        )
    return out


KINDS: dict[str, Adapter] = {
    "remotive": remotive,
    "remoteok": remoteok,
    "himalayas": himalayas,
    "jobicy": jobicy,
    "workingnomads": workingnomads,
    "rss": rss,
    "hn": hn,
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "odoo": odoo,
}


# ------------------------------------------------------------------ registry


def builtin() -> list[Source]:
    text = (
        files("workgraph.agents.career.leads")
        .joinpath("sources.toml")
        .read_text("utf-8")
    )
    data = tomllib.loads(text)
    out = [
        Source(
            name=str(s["name"]),
            label=str(s.get("label") or s["name"]),
            kind=str(s["kind"]),
            url=str(s.get("url") or (s.get("urls") or [""])[0]),
            pages=int(s.get("pages", 1)),
            terms=str(s.get("terms") or ""),
            urls=[str(u) for u in s.get("urls", [])],
            ai=bool(s.get("ai", False)),
            fresh=bool(s.get("fresh", False)),
        )
        for s in data.get("source", [])
    ]
    for c in data.get("company", []):
        out.append(
            _company(
                str(c["board"]), str(c.get("label") or ""), bool(c.get("ai", False))
            )
        )
    return out


def _company(
    board: str, label: str = "", ai: bool = False, builtin: bool = True
) -> Source:
    kind, _, token = board.partition(":")
    return Source(
        name=f"{kind}:{token}",
        label=label or token,
        kind=kind,
        url=token,  # the adapter builds the public API URL from the board token
        ai=ai,
        builtin=builtin,
        fresh=True,  # one public ATS API call per board
    )


def all_sources(cfg: Any, bookmarked: Sequence[str] = ()) -> list[Source]:
    """Built-in sources plus the developer's companies and the company boards
    in their bookmarks (``bookmarked``, "greenhouse:board" etc.)."""
    out = builtin()
    names = {s.name for s in out}
    for board in cfg.companies:
        if board not in names:
            out.append(_company(board, builtin=False))
            names.add(board)
    for board in bookmarked:
        if board not in names:
            out.append(replace(_company(board, builtin=False), bookmarked=True))
            names.add(board)
    return out


def enabled(cfg: Any, bookmarked: Sequence[str] = ()) -> list[Source]:
    """All sources minus the ones turned off."""
    return [s for s in all_sources(cfg, bookmarked) if cfg.sources.get(s.name, True)]


@featurelog.feature("sources")
def collect(
    sources: list[Source], fetch: Fetch, log: Callable[[str], None] = lambda _m: None
) -> tuple[list[Lead], dict[str, str]]:
    """Every lead from every source; ``status``: source -> "N leads" or the
    error. A failed weekly check of a ``moved`` board is logged, not filed."""
    leads: list[Lead] = []
    status: dict[str, str] = {}
    for src in sources:
        adapter = KINDS.get(src.kind)
        if adapter is None:
            status[src.name] = f"error: unknown kind {src.kind}"
            continue
        got: list[Lead] = []
        errors: list[str] = []
        for url in src.all_urls():
            try:
                got += [
                    x
                    for x in adapter(replace(src, url=url), fetch)
                    if x.url and x.title
                ]
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                errors.append(f"{type(exc).__name__}: {str(exc)[:120]}")
                if isinstance(exc, urllib.error.HTTPError):
                    exc.close()  # its response body: never left open
        if errors and not got:
            status[src.name] = f"error: {errors[0]}"
            log(f"{src.name}: {status[src.name]}")
            if not src.moved and not (
                boards.is_board(src.name) and boards.gone_code(status[src.name])
            ):
                # a board "not found" is tracked in boards.json (ADR-0103)
                featurelog.problem("source-error", errors[0], source=src.name)
            continue
        status[src.name] = f"{len(got)} leads" + (
            f" ({len(errors)} query error(s))" if errors else ""
        )
        leads.extend(got)
    return leads, status
