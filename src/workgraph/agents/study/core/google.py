# SPDX-License-Identifier: Apache-2.0
"""The one rule book for your Google session (ADR-0077 §39.1).

Google sends a "suspicious sign-in" alert when it sees your session used by
something that is not you in your browser. Three rules keep that from
happening; each has one place that enforces it, whatever the caller does:

1. **A browser workgraph drives never reaches Google.** Every Chrome started
   with a DevTools port gets :func:`browser_flags` (the names of Google's
   session hosts do not resolve there), and the DevTools client
   (``siteindex.cdp.Cdp``) does not open, read or script a Google tab.
2. **A window you sign in to is never driven.** ``siteindex.signin_window``
   starts an ordinary Chrome with no DevTools port; workgraph learns that you
   are done from the cookie *names* on disk and the window list.
3. **Google's cookies stay in the browser.** ``core.cookies.for_host`` gives
   none for a Google host unless the caller says ``google=True``: only after
   ``study site signin --google auto`` (config ``site_google_auto``, default
   off) or for a command you typed for exactly that (YouTube subscriptions).

We do not disguise the browser.
"""

from __future__ import annotations

import re
import urllib.parse

SIGNIN = "accounts.google.com"
# Google keeps your session on google.com, youtube.com and your country's Google
# (google.co.in), and every subdomain gets it (cloud.google.com).
_SESSION_HOST = re.compile(
    r"(?:^|\.)(?:google\.(?:com|(?:com?\.)?[a-z]{2})|youtube\.com)$", re.I
)
_SIGNED = re.compile(r"^(?:__Secure-[13]P)?SID$|^SAPISID$")

# The same hosts as Chrome host patterns, plus Google's token servers. Fonts and
# scripts (googleapis.com, gstatic.com) get no session and still load;
# ai.google.dev and sre.google hold none either.
BLOCKED = (
    SIGNIN,
    "accounts.youtube.com",
    "oauthaccountmanager.googleapis.com",
    "oauth2.googleapis.com",
    "google.com",
    "*.google.com",
    "youtube.com",
    "*.youtube.com",
    *(f"{sub}google.{tld}" for tld in ("??", "co.??", "com.??") for sub in ("", "*.")),
)


def session_host(host: str) -> bool:
    """Does a request to ``host`` (or a cookie of that domain) carry your
    Google session?"""
    return bool(_SESSION_HOST.search(host.split(":")[0].strip().lstrip(".")))


def session_url(url: str) -> bool:
    return session_host(urllib.parse.urlsplit(url).hostname or "")


def signed_in(names: list[str] | set[str]) -> bool:
    """Do these cookie names of a Google host show a signed-in session?"""
    return any(_SIGNED.match(n) for n in names)


def browser_flags(allowed: bool = False) -> list[str]:
    """Chrome arguments every browser with a DevTools port gets: Google's
    session hosts do not resolve (``allowed``: you turned ``--google auto`` on)."""
    if allowed:
        return []
    return ["--host-resolver-rules=" + ",".join(f"MAP {h} ~NOTFOUND" for h in BLOCKED)]
