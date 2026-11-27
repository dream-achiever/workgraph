# SPDX-License-Identifier: Apache-2.0
"""Index a website signed in as you, without ever handling a password
(ADR-0077 §39).

- **Are you signed in?** ``signed_in`` looks only at the *names* of the
  site's cookies in your Chromium browsers (a session, auth or token cookie);
  no value is decrypted for this.
- **Which sites to sign in to?** ``todo`` ranks indexed sites where signing
  in unlocks more: pages that showed a sign-in or premium wall, course sites,
  and the sites you bookmarked most, not yet signed in.
- **Sign in**: ``open_site`` opens the site in your browser
  (``site_browser``); you sign in there yourself (for example "Sign in with
  Google" with your own account). The next index run sends that browser
  session to that site only (``sites.signed_fetch``).
- **Right account?** ``account_check`` reads the signed-in home page and
  compares it, on this Mac, with ``site_account`` from your study config:
  ``match``, ``other`` (a different email shows) or ``unknown``. The account
  is never sent to any site and never written into the index.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cookies
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.feeds import Fetch

Log = Callable[[str], None]
Runner = Callable[[list[str]], int]
_SESSION = re.compile(  # a cookie that exists only while you are signed in
    r"sess|auth|token|login|logged|jwt|^sid$|_sid$|^uid$|user_?id|_identity",
    re.I,
)
_NOT_SESSION = re.compile(r"csrf|xsrf|^_ga|^_gid|consent|cookie_?banner", re.I)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_NOT_PERSONAL = re.compile(
    r"^(?:support|help|info|contact|hello|team|privacy|legal|admin|noreply|"
    r"no-reply|feedback|careers|jobs|press|sales|abuse|security)@",
    re.I,
)


def cookie_names(home: Path, host: str, profile: str = "") -> list[str]:
    """Names of the site's live cookies across your Chromium browsers."""
    now_us = int(time.time() * 1_000_000) + cookies.EPOCH_DELTA_US
    names: set[str] = set()
    for _, db in cookies.stores(home, profile):
        for h in {host, host.removeprefix("www.")}:
            try:
                _, found = cookies.rows(db, h, now_us)
            except Exception:
                continue
            names.update(name for name, *_ in found)
    return sorted(names)


def signed_in(home: Path, host: str, profile: str = "") -> bool:
    return any(
        _SESSION.search(n) and not _NOT_SESSION.search(n)
        for n in cookie_names(home, host, profile)
    )


def account_check(raw: str, account: str) -> str:
    """``match`` / ``other`` / ``unknown``: does the signed-in page show your
    account? Compared here only."""
    if not account or not raw:
        return "unknown"
    low = raw.lower()
    acc = account.lower().strip()
    if acc in low:
        return "match"
    shown = {e.lower() for e in _EMAIL.findall(raw[:2_000_000])}
    shown = {
        e
        for e in shown
        if not _NOT_PERSONAL.match(e)
        and not e.endswith((".png", ".jpg", ".svg", ".webp"))
    }
    if shown and acc not in shown:
        return "other"
    return "unknown"


def check(
    paths: HubPaths,
    site: dict[str, Any],
    account: str,
    get: Fetch,
    log: Log = lambda m: None,
) -> str:
    """Account check of one signed-in site, remembered in its index."""
    try:
        raw = get(site["url"]).decode("utf-8", errors="replace")
    except Exception as exc:
        log(f"site {site['host']}: account check failed ({type(exc).__name__})")
        return "unknown"
    got = account_check(raw, account)
    with store.connect(paths, site["host"]) as con:
        store.set_meta(con, "account", got)
    return got


def todo(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    home: Path,
    limit: int = 30,
    is_signed: Callable[[Path, str], bool] | None = None,
) -> list[dict[str, Any]]:
    """Sites where signing in unlocks the most, best first."""
    is_signed = is_signed or (lambda h, host: signed_in(h, host))
    known = set(store.hosts(paths))
    out = []
    for s in sites:
        host = s["host"]
        walls = courses = 0
        account = None
        if store.folder(paths, host).name in known:
            with store.connect(paths, host) as con:
                walls = con.execute(
                    "SELECT COUNT(*) FROM pages WHERE status IN ('signin','premium')"
                ).fetchone()[0]
                courses = con.execute(
                    "SELECT COUNT(*) FROM pages WHERE status='ok' AND kind IN "
                    "('course','lesson','problem-list','problem')"
                ).fetchone()[0]
                account = store.get_meta(con, "account")
        signed = is_signed(home, host)
        value = 3 * walls + min(courses, 30) + int(s.get("bookmarks") or 0)
        if signed and account != "other":
            continue
        out.append(
            {
                "host": host,
                "url": s["url"],
                "signed": signed,
                "walls": walls,
                "courses": courses,
                "bookmarks": s.get("bookmarks", 0),
                "account": account or "",
                "value": value,
                "why": (
                    "signed in with another account"
                    if account == "other"
                    else f"{walls} pages behind sign-in"
                    if walls
                    else "course or problem site"
                    if courses
                    else "many bookmarks"
                ),
            }
        )
    out.sort(key=lambda r: (-r["value"], r["host"]))
    return out[:limit]


def _run(argv: list[str]) -> int:
    try:
        return subprocess.run(argv, check=False, timeout=30).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


def open_site(url: str, browser: str, run: Runner = _run) -> bool:
    """Open ``url`` in your browser for you to sign in (macOS ``open``)."""
    if not url.startswith("https://"):
        return False
    argv = ["/usr/bin/open", "-a", browser, url] if browser else ["/usr/bin/open", url]
    return run(argv) == 0
