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
    from workgraph.agents.study import bookmarks
    from workgraph.agents.study.sites_bookmarks import INTERNAL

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
    from workgraph.agents.study import bookmarks
    from workgraph.agents.study import siteindex_crawl as crawl

    out: dict[str, str] = {}
    for url, row in bookmarks.items(paths):
        if row.get("route") != "study" and row.get("type") != "home":
            continue
        host = str(row.get("host") or bookmarks.host_of(url))
        if host and "." in host and crawl._skip_host(host):
            out.setdefault(host, f"skipped: {_skip_kind(host)}, not indexed")
    return out


def _why(host: str, alive: dict[str, Any], bad: Any) -> str:
    from workgraph.agents.study import siteindex_blocklist

    st = alive.get(host) or {}
    state = str(st.get("state") or "")
    if state == "moved" and st.get("final"):
        return f"moved: now read as {st['final']}"
    if state in STATE_WHY:
        return STATE_WHY[state]
    if siteindex_blocklist.listed(host, bad):
        return "blocked: on the malware/phishing blocklist"
    from workgraph.agents.study.siteindex_never import reason

    if why := reason(host):
        return why
    return "company site: only its engineering blog or posts are read"


def left_out(paths: HubPaths, shown: set[str]) -> list[tuple[str, str]]:
    """(host, reason) for every study website not in ``shown``, sorted by
    reason then host. Status must not fail, so on any error it is empty."""
    from workgraph.agents.study import siteindex_alive, siteindex_blocklist
    from workgraph.agents.study import siteindex_crawl as crawl

    try:
        raw = [str(s["host"]) for s in crawl.candidates(paths, alive=False)]
        alive = siteindex_alive.load(paths)
        bad = siteindex_blocklist.load(paths)
        from workgraph.agents.study.siteindex_signin import choices

        skip = {h for h, c in choices(paths).items() if c == "skip"}
        out = {
            h: REMOVED if h in skip else _why(h, alive, bad)
            for h in dict.fromkeys(raw)
            if h not in shown
        }
        for h, why in _skipped(paths).items():
            if h not in shown:
                out.setdefault(h, why)
    except Exception:  # status still shows the indexed and waiting sites
        return []
    return sorted(out.items(), key=lambda kv: (kv[1].split(":")[0], kv[0]))
