# SPDX-License-Identifier: Apache-2.0
"""Conditional GET for pages read before (ADR-0077 §39, goal crawl).

A page kept with an ``ETag`` or ``Last-Modified`` is asked for again with
``If-None-Match`` / ``If-Modified-Since``: a ``304 Not Modified`` costs the
site almost nothing and the index keeps its copy. Public pages only: a
signed-in or browser-rendered read goes through its own fetch.
"""

from __future__ import annotations

import http.client
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from workgraph.agents.hub import feeds


@dataclass
class Got:
    body: bytes | None  # None: not modified
    etag: str = ""
    modified: str = ""


Conditional = Callable[[str, str, str], Got]


def get(url: str, etag: str = "", modified: str = "") -> Got:
    wire = feeds.public_url(feeds.wire_url(url))  # check the URL that is sent
    headers = {
        "User-Agent": feeds.UA,
        "Accept": "text/html, application/xhtml+xml;q=0.9, */*;q=0.5",
        "Accept-Encoding": "gzip",
    }
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    req = urllib.request.Request(wire, headers=headers)
    try:
        with feeds._OPENER.open(req, timeout=feeds.TIMEOUT_S) as resp:
            data: bytes = feeds.read_body(resp, feeds.MAX_BYTES + 1)
            enc = resp.headers.get("Content-Encoding", "")
            ctype = str(resp.headers.get("Content-Type", "") or "")
            feeds.bot_check(url, resp.headers, data)
            tag = resp.headers.get("ETag", "") or ""
            mod = resp.headers.get("Last-Modified", "") or ""
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return Got(None, etag, modified)
        raise
    except http.client.HTTPException as exc:
        raise OSError(f"{url}: {type(exc).__name__}") from exc
    data = feeds.too_large(data, ctype, cut=True)  # a page, not a feed
    if enc == "gzip" or data[:2] == b"\x1f\x8b":
        data = feeds.gunzip(data, feeds.MAX_BYTES * 4)
    return Got(data, tag[:200], mod[:100])


def page(url: str, private: dict[str, str] | None = None) -> bytes:
    """A site page for the index: ``feeds.fetch`` that cuts a web page over
    ``feeds.MAX_BYTES`` instead of refusing it."""
    return feeds.fetch(url, private, cut=True)


def cert_error(exc: BaseException) -> bool:
    """Did Python refuse the site's TLS certificate? Often the site leaves an
    intermediate certificate out of its chain (lecloud.net): browsers and
    curl fetch it, Python's ssl does not, so the site is up but unreadable
    here."""
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, ssl.SSLCertVerificationError) or (
        "CERTIFICATE_VERIFY_FAILED" in str(reason)
    )


def refused(exc: urllib.error.HTTPError) -> str:
    """The page state of an HTTP error ``reason_of`` reads wrong, else ''."""
    if exc.code == 401:
        # the web server's own password box ("Under maintenance"): the site is
        # closed, there is no account to sign in with (damienkatz.net had 22
        # pages "behind a sign-in" and a daily sign-in try, 2026-12-26)
        asks = str(exc.headers.get("WWW-Authenticate") or "") if exc.headers else ""
        # Digest too: hackage.haskell.org's /maintain and /tags/edit pages
        if asks.strip().lower().startswith(("basic", "digest")):
            exc.close()
            return "gone"
    if exc.code == 405:
        # a plain GET "Not Allowed": the site refuses us, the Mac is online
        # (helpnetsecurity.com: 25 pages kept as network failures, 2027-01-02)
        exc.close()
        return "blocked"
    return ""
