"""Websites `study site status` would otherwise hide: every study bookmark's
site the indexer does not read, with the reason (ADR-0077 §39).

The indexer's list (``siteindex_crawl.candidates``) leaves out dead, parked
and moved sites, company sites it reads through their engineering blog,
blocklisted sites and hosts that are not study websites (social, jobs,
video). Status lists them too, so it accounts for every website."""

from __future__ import annotations

from typing import Any

from workgraph.agents.context import HubPaths

# what each alive-check state means, in a few words
STATE_WHY = {
    "dead": "gone: the site no longer answers",
    "parked": "gone: the domain is parked or for sale",
    "repurposed": "gone: the domain now holds another site",
    "insecure": "gone: the site's certificate cannot be trusted",
    "notfound": "gone: the bookmarked pages are not there any more",
    "malicious": "gone: the site was flagged as malicious",
}
# a site you removed (study site signin --skip / --skip-from / review)
REMOVED = "removed by you: never indexed (undo: study site signin --undo HOST)"


def _skip_kind(host: str) -> str:
    """Why a bookmarked host is never indexed (siteindex_crawl._skip_host)."""
    from workgraph.agents.study.browser import bookmarks
    from workgraph.agents.study.learnsites.sites_bookmarks import INTERNAL

    if host.split(".")[0] in INTERNAL:
        return "internal address"
    for name, hosts in (
        ("social", bookmarks.SOCIAL_HOSTS),
        ("jobs", bookmarks.JOB_HOSTS),
        ("video", bookmarks.VIDEO_HOSTS),
        ("downloads", bookmarks.DOWNLOAD_HOSTS),
        ("documents", bookmarks.DOC_HOSTS),
    ):
        if bookmarks._is(host, hosts):
            return f"{name} site"
    if host.startswith(("careers.", "jobs.")):
        return "jobs site"
    if host.startswith("mail."):
        return "mail site"
    return "not a study website"


def _skipped(paths: HubPaths) -> dict[str, str]:
    """Study bookmarks' hosts the indexer never reads, with the reason."""
    from workgraph.agents.study.browser import bookmarks
    from workgraph.agents.study.siteindex import crawl

    out: dict[str, str] = {}
    for url, row in bookmarks.items(paths):
        if row.get("route") != "study" and row.get("type") != "home":
            continue
        host = str(row.get("host") or bookmarks.host_of(url))
        if host and "." in host and crawl._skip_host(host):
            out.setdefault(host, f"skipped: {_skip_kind(host)}, not indexed")
    return out


# a company/career site the indexer drops: every page you bookmarked is a job
JOBS_ONLY = "jobs pages only: nothing to study bookmarked here, no known blog"
COMPANY = "company site: only its engineering blog or posts are read"


def _blog_progress(blog: str, rows: dict[str, dict[str, Any]]) -> str:
    """'eng.lyft.com, 62% done, 213 pages read' or 'not indexed yet'."""
    r = rows.get(blog)
    if not r:
        return f"{blog}, not indexed yet"
    if r.get("state") == "nothing found":  # query.finish: finished, 0 indexed
        return f"{blog}, nothing found ({r.get('empty_why') or 'no URLs found'})"
    done = round(float(r.get("progress") or 0) * 100)
    ok = int(r.get("ok") or 0)
    return f"{blog}, {done}% done, {ok} page{'' if ok == 1 else 's'} read"


def _company_why(
    host: str, site: dict[str, Any], mine: dict[str, str], rows: dict[str, Any]
) -> str:
    """Which blog a company site is read through and how far it got, or
    that only job pages were bookmarked there (siteindex_companies.apply,
    siteindex_company_posts.restrict)."""
    import urllib.parse

    from workgraph.agents.study.siteindex import companies

    blog = companies.blog_for(host, mine)
    if blog is None and (brand := companies.brand_of(host)):
        blog = companies.readable_blog(brand)  # a docs/product subdomain
    if blog:
        u = urllib.parse.urlsplit(blog)
        bhost = u.netloc.lower().removeprefix("www.")
        if bhost == "medium.com" and (slug := u.path.strip("/").split("/")[0]):
            bhost = f"{bhost}/{slug.lower()}"  # one publication, not all Medium
        return f"company site: read through its blog {_blog_progress(bhost, rows)}"
    if blog == "" or companies.jobs_only(list(site.get("seeds") or [])):
        return JOBS_ONLY
    return COMPANY


def _why(host: str, alive: dict[str, Any], bad: Any) -> str:
    from workgraph.agents.study.siteindex import blocklist as siteindex_blocklist

    st = alive.get(host) or {}
    state = str(st.get("state") or "")
    if state == "moved" and st.get("final"):
        return f"moved: now read as {st['final']}"
    if state in STATE_WHY:
        return STATE_WHY[state]
    if siteindex_blocklist.listed(host, bad):
        return "blocked: on the malware/phishing blocklist"
    from workgraph.agents.study.siteindex.never import reason

    if why := reason(host):
        return why
    return COMPANY


def left_out(
    paths: HubPaths, shown: set[str], rows: list[dict[str, Any]] | None = None
) -> list[tuple[str, str]]:
    """(host, reason) for every study website not in ``shown``, sorted by
    reason then host. ``rows`` (status rows) give a company site's blog
    progress. Status must not fail, so on any error it is empty."""
    from workgraph.agents.study.siteindex import (
        alive as siteindex_alive,
    )
    from workgraph.agents.study.siteindex import (
        blocklist as siteindex_blocklist,
    )
    from workgraph.agents.study.siteindex import crawl

    try:
        sites = {str(s["host"]): s for s in crawl.candidates(paths, alive=False)}
        raw = list(sites)
        alive = siteindex_alive.load(paths)
        bad = siteindex_blocklist.load(paths)
        from workgraph.agents.study.siteindex.signin import choices

        skip = {h for h, c in choices(paths).items() if c == "skip"}
        from workgraph.agents.study.siteindex import companies

        mine = companies.overrides(paths)
        by_host = {str(r["host"]): r for r in rows or ()}
        if rows:
            from workgraph.agents.study.siteindex import blog_status as bs

            by_host |= {str(r["host"]): r for r in bs.publications(paths)}
        out = {
            h: REMOVED if h in skip else _why(h, alive, bad)
            for h in dict.fromkeys(raw)
            if h not in shown
        }
        for h, why in out.items():
            if why == COMPANY:
                out[h] = _company_why(h, sites[h], mine, by_host)
        for h, why in _skipped(paths).items():
            if h not in shown:
                out.setdefault(h, why)
    except Exception:  # c) status still shows the indexed and waiting sites
        from workgraph import report

        report.exception("study-sites", "list left-out sites")
        return []
    return sorted(out.items(), key=lambda kv: (kv[1].split(":")[0], kv[0]))
