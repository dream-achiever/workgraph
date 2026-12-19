# SPDX-License-Identifier: Apache-2.0
"""Web search for a lead's application page when no other step found it
(ADR-0086).

Only official search APIs, with the developer's own key. Both supported
providers (Google Programmable Search, Brave Search) now cost money or need a
card, so ``make_search`` refuses them (ADR-0090) and this step stays off
until a provider is free with no card on file. Search result
pages are never scraped. The key is a reference (``keychain:service/account``
or ``env:NAME``) read at call time and never logged; set it with
``workgraph agents secret set keychain:workgraph-search/<provider>``.

A result is taken only when it is an application form (an ATS link) or a page
on the company's own site whose title matches the job; job boards and
aggregators are skipped. ``per_day`` caps the queries (free tiers are small).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career.leads import applylink
from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads.config import SearchConfig
from workgraph.agents.career.leads.fetch import UA
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import read_obj, write_obj
from workgraph.agents.context import HubPaths
from workgraph.agents.study import feeds

# Aggregators and boards: their pages are what we are trying to skip.
SKIP_HOSTS = (
    *applylink._BOARD_HOSTS,
    "glassdoor.", "ziprecruiter.", "monster.", "simplyhired.", "careerbuilder.",
    "remoterocketship.", "remotewx.", "jooble.", "talent.com", "wellfound.com",
    "builtin.com", "dice.com", "naukri.com", "foundit.", "instahyre.", "jobgether.",
    "remote.co", "flexjobs.", "otta.com", "welcometothejungle.", "levels.fyi",
    "facebook.com", "twitter.com", "x.com", "reddit.com", "youtube.com", "medium.com",
    "lever.co/", "greenhouse.io/", "ashbyhq.com/",  # board roots, not job forms
)  # fmt: skip

Result = dict[str, str]  # {"title", "url", "snippet"}
Search = Callable[[str], list[Result]]


# ------------------------------------------------------------------ secrets


def read_secret(ref: str) -> str:
    """The value behind a reference; never printed or logged."""
    if ref.startswith("env:"):
        return os.environ.get(ref[4:], "").strip()
    if ref.startswith("keychain:"):
        service, _, account = ref[len("keychain:") :].partition("/")
        done = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service,
             "-a", account, "-w"],
            capture_output=True, text=True, check=False, timeout=20,
        )  # fmt: skip
        return done.stdout.strip() if done.returncode == 0 else ""
    return ""


# ---------------------------------------------------------------- providers


def _get_json(url: str, headers: dict[str, str]) -> Any:
    feeds.public_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": UA, **headers})
    with feeds._OPENER.open(req, timeout=20) as resp:
        return json.loads(resp.read(2_000_000))


# workgraph never uses a service that costs money or needs a card (ADR-0090).
# Checked 2026-12-01: Brave Search API needs a credit card for every plan and
# bills past its monthly credit; Google's Custom Search JSON API is closed to
# new customers, bills past 100 queries a day and ends on 2027-01-01.
PAID = {
    "brave": "Brave Search API needs a credit card and bills past its credit",
    "google": "Google Custom Search JSON API bills past 100 queries a day and "
    "is closed to new customers",
}


def make_search(sc: SearchConfig, get: Callable[..., Any] = _get_json) -> Search:
    """A search function for the configured provider; raises when unusable."""
    if not sc.provider:
        raise ValueError("web search is off (career leads config --search-provider)")
    if sc.provider in PAID:
        raise ValueError(
            f"{PAID[sc.provider]}; workgraph uses nothing that costs money "
            "(ADR-0090), so leads are found without web search"
        )
    key = read_secret(sc.key)
    if not key:
        raise ValueError(f"no search key behind {sc.key or '(none)'}")
    if sc.provider == "google":
        if not sc.cx:
            raise ValueError("Google search needs the engine id (--search-cx)")

        def google(query: str) -> list[Result]:
            q = urllib.parse.urlencode({"key": key, "cx": sc.cx, "q": query, "num": 10})
            data = get(f"https://www.googleapis.com/customsearch/v1?{q}", {})
            return [
                {"title": str(i.get("title", "")), "url": str(i.get("link", "")),
                 "snippet": str(i.get("snippet", ""))}
                for i in data.get("items") or []
            ]  # fmt: skip

        return google

    def brave(query: str) -> list[Result]:
        q = urllib.parse.urlencode({"q": query, "count": 10})
        data = get(
            f"https://api.search.brave.com/res/v1/web/search?{q}",
            {"X-Subscription-Token": key, "Accept": "application/json"},
        )
        return [
            {"title": str(i.get("title", "")), "url": str(i.get("url", "")),
             "snippet": str(i.get("description", ""))}
            for i in (data.get("web") or {}).get("results") or []
        ]  # fmt: skip

    return brave


# ------------------------------------------------------------------- choice


def queries(lead: Lead) -> list[str]:
    title = re.sub(r"[^\w\s/&+#.-]", " ", lead.title).strip()
    title = " ".join(title.split())
    return [f'"{title}" {lead.company} apply', f"{lead.company} careers {title}"]


def _skip(url: str) -> bool:
    low = url.lower()
    host = urllib.parse.urlsplit(low).hostname or ""
    if any(s in low if "/" in s else s in host for s in SKIP_HOSTS):
        return applylink.match_form(url) is None  # an ATS job form is fine
    return False


def _company_site(url: str, lead: Lead) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").replace("-", "")
    return any(
        s.replace("-", "") in host for s in applylink.slugs(lead.company) if len(s) >= 3
    )


def pick(lead: Lead, results: list[Result]) -> applylink.ApplyLink | None:
    """An ATS form for this job, else the company's own page for it."""
    for r in results:
        hit = applylink.match_form(r["url"])
        if hit and (applylink.same_title(lead.title, _page_title(r["title"]))
                    or _company_site(r["url"], lead) or hit.slug in
                    applylink.slugs(lead.company, lead.url)):  # fmt: skip
            return hit
    for r in results:
        if _skip(r["url"]) or not _company_site(r["url"], lead):
            continue
        if applylink.same_title(lead.title, _page_title(r["title"])):
            return applylink.ApplyLink(applylink._clean(r["url"]), "employer", "")
    return None


def _page_title(title: str) -> str:
    """ "ML Engineer - Acme Careers" / "Job Application for X at Y" -> the job."""
    t = re.sub(r"^(job application for|apply for|apply to)\s+", "", title, flags=re.I)
    t = re.split(r"\s+at\s+|\s+@\s+", t, maxsplit=1)[0]
    return t


# --------------------------------------------------------------------- run


def usage_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "search-usage.json"


def problem(paths: HubPaths) -> str:
    """Why the last search run stopped early ("" when it worked)."""
    return str(read_obj(usage_path(paths)).get("problem", "") or "")


def explain(exc: BaseException, key_ref: str = "") -> str:
    """A failed call in words the developer can act on. Never the message
    text itself: a Google request URL carries the key."""
    code = getattr(exc, "code", None)
    if code in (401, 403, 422):
        fix = f"workgraph agents secret set {key_ref}" if key_ref else "a new key"
        return (
            f"the search provider rejected the key (HTTP {code}); "
            f"store a new one: {fix}"
        )
    if code == 429:
        return "the search provider's rate limit or free quota is used (HTTP 429)"
    return f"web search failed: {type(exc).__name__} {code or ''}".rstrip()


def find(
    paths: HubPaths, leads: list[Lead], search: Search, per_day: int,
    log: Callable[[str], None] = lambda _m: None, key_ref: str = "",
) -> dict[str, applylink.ApplyLink]:  # fmt: skip
    """Search for each lead (in order) until today's query budget is used.

    Returns a form for each lead found, and the board page marked
    ``NOT_FOUND`` for each lead whose every query ran without a hit. A lead
    cut off by the budget or by a failed call is left out, so the next run
    searches it again."""
    today = clock.today().isoformat()
    usage = read_obj(usage_path(paths))
    used = int(usage.get(today, 0) or 0)
    out: dict[str, applylink.ApplyLink] = {}
    stop = ""
    for lead in leads:
        hit = None
        for q in queries(lead):
            if used >= per_day:
                log(f"web search: today's {per_day} queries are used")
                stop = "budget"
                break
            used += 1
            try:
                hit = pick(lead, search(q))
            except (OSError, ValueError) as exc:
                stop = explain(exc, key_ref)
                log(stop)
                break
            if hit:
                hit.how = f"found by web search ({q})"
                break
        if hit:
            out[lead.id] = hit
        elif not stop:
            out[lead.id] = applylink.ApplyLink(lead.url, "board", applylink.NOT_FOUND)
        if stop:
            break
    saved: dict[str, Any] = {today: used}
    if stop and stop != "budget":
        saved["problem"] = stop
    write_obj(usage_path(paths), saved)
    return out
