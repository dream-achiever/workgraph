# SPDX-License-Identifier: Apache-2.0
"""Known malware and phishing hosts never get indexed (ADR-0077 §39).

A bookmark can point at a host that now spreads malware or phishes (a
domain that changed hands, a hacked blog). Two free public lists, no key
and no account, name such hosts: the malware-filter project's copies of
abuse.ch URLhaus (malware) and of PhishTank/OpenPhish (phishing). They are
downloaded at most once a day into ``siteindex/blocklist.txt``; a failed
download keeps the last copy. ``listed`` matches a host or any parent
domain, except shared hosting parents (``github.io``, ``blogspot.com``):
one bad ``x.github.io`` does not make every GitHub Pages site bad.
"""

from __future__ import annotations

import datetime as dt
import urllib.request
from collections.abc import Callable
from pathlib import Path

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_store as store

SOURCES = (
    "https://malware-filter.gitlab.io/malware-filter/urlhaus-filter-hosts.txt",
    "https://malware-filter.gitlab.io/malware-filter/phishing-filter-hosts.txt",
)
MAX_AGE_DAYS = 1
TIMEOUT_S = 30.0
UA = "workgraph-study/1 (blocklist)"
# parents shared by many unrelated owners: only an exact entry counts there
SHARED = frozenset(
    {
        "github.io", "github.com", "githubusercontent.com", "gitlab.io",
        "medium.com", "substack.com", "blogspot.com", "wordpress.com",
        "weebly.com", "weeblysite.com", "wixsite.com", "netlify.app",
        "vercel.app", "pages.dev", "web.app", "firebaseapp.com",
        "herokuapp.com", "googleusercontent.com", "appspot.com",
        "amazonaws.com", "cloudfront.net", "azurewebsites.net",
        "notion.site", "hashnode.dev", "dev.to", "glitch.me", "repl.co",
        "sites.google.com", "google.com", "docs.google.com",
    }
)  # fmt: skip

Fetch = Callable[[str], bytes]


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        data: bytes = r.read()
    return data


def path_of(paths: HubPaths) -> Path:
    return store.root(paths) / "blocklist.txt"


def parse(text: str) -> set[str]:
    """Hosts from a hosts file (``0.0.0.0 bad.example``) or a plain list."""
    out = set()
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if not line:
            continue
        host = line.split()[-1].removeprefix("www.")
        if "." in host and host not in ("0.0.0.0", "127.0.0.1", "localhost"):
            out.add(host)
    return out


def load(paths: HubPaths) -> set[str]:
    try:
        return parse(path_of(paths).read_text(encoding="utf-8"))
    except OSError:
        return set()


def refresh(
    paths: HubPaths,
    fetch: Fetch | None = None,
    today: dt.date | None = None,
    log: Callable[[str], None] = lambda m: None,
) -> set[str]:
    """Download the lists when the copy is older than ``MAX_AGE_DAYS``; the
    old copy stays when a download fails (offline, list moved)."""
    fetch = fetch or _fetch  # looked up per call, so tests can replace it
    p = path_of(paths)
    day = today or clock.today()
    try:
        age = (day - clock.date_at(p.stat().st_mtime)).days
    except OSError:
        age = None
    if age is not None and age < MAX_AGE_DAYS:
        return load(paths)
    got: set[str] = set()
    for url in SOURCES:
        try:
            got |= parse(fetch(url).decode("utf-8", errors="replace"))
        except (OSError, ValueError) as exc:
            log(f"blocklist: {url} not read ({str(exc)[:80]}); kept the last copy")
            return load(paths)
    if not got:
        return load(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(
        f"# malware and phishing hosts, from {', '.join(SOURCES)}\n"
        + "\n".join(sorted(got))
        + "\n",
        encoding="utf-8",
    )
    tmp.replace(p)
    log(f"blocklist: {len(got)} malware/phishing hosts")
    return got


def listed(host: str, bad: set[str]) -> str:
    """The blocklist entry ``host`` falls under ("" when none)."""
    h = host.lower().split(":")[0].removeprefix("www.")
    if h in bad:
        return h
    parts = h.split(".")
    for i in range(1, len(parts) - 1):
        parent = ".".join(parts[i:])
        if parent in SHARED:
            return ""
        if parent in bad:
            return parent
    return ""
