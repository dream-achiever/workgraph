# SPDX-License-Identifier: Apache-2.0
"""A blocked page from its Common Crawl copy (ADR-0077 §39, 2026-12-13).

A bot block (Cloudflare on Medium-hosted engineering blogs, 403 on ACM,
DZone, Semaphore) refuses the page; the Internet Archive (``_wayback``) is the
first fallback, but it holds no readable copy of many articles: about 370 goal
pages stayed ``blocked`` across 25 sites (itnext.io 80, Palantir 18, Razorpay
15). Common Crawl is a free, public web archive (no account, no key, no
card): an index (``index.commoncrawl.org``) says which archive file holds a
page and where, and one ranged GET (``data.commoncrawl.org``) reads only that
record. That is a second archive, the same kind of route as the Internet
Archive; it never asks the blocked site itself, sends no cookie and never
evades a bot check.

Polite and bounded: only the newest ``CRAWLS`` crawls are asked, a record
over ``MAX_RECORD`` is skipped, and when the index fails (not "no copy": a
timeout or a 5xx) Common Crawl is left alone for ``PAUSE_S`` in this process.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import ClassVar

from workgraph.agents.study import feeds
from workgraph.agents.study.feeds import Fetch
from workgraph.agents.study.siteindex_extract import Extract, extract

COLLINFO = "https://index.commoncrawl.org/collinfo.json"
DATA = "https://data.commoncrawl.org/"
CRAWLS = 3  # newest crawls asked per page
MAX_RECORD = 4_000_000  # bytes of one compressed WARC record
MIN_TEXT = 400  # like an Internet Archive copy (``_wayback``)
PAUSE_S = 1800.0  # index down: leave Common Crawl alone this long
COLLINFO_TTL_S = 6 * 3600.0

# (url, first byte, last byte) -> the bytes of that range
RangeFetch = Callable[[str, int, int], bytes]


class NoCrawlCopy(ValueError):
    """Common Crawl has no readable (HTTP 200, HTML) copy of the page."""


class _State:
    apis: ClassVar[list[str]] = []
    apis_at = 0.0
    down_until = 0.0


def reset() -> None:
    """Forget the crawl list and any pause (tests; a new run)."""
    _State.apis, _State.apis_at, _State.down_until = [], 0.0, 0.0


def _range(url: str, first: int, last: int) -> bytes:
    """GET bytes ``first..last`` of a public archive file."""
    req = urllib.request.Request(
        feeds.public_url(url),
        headers={"User-Agent": feeds.UA, "Range": f"bytes={first}-{last}"},
    )
    with feeds._OPENER.open(req, timeout=feeds.TIMEOUT_S) as resp:
        return feeds.read_body(resp, MAX_RECORD + 1)


def _apis(get: Fetch) -> list[str]:
    now = time.monotonic()
    if _State.apis and now - _State.apis_at < COLLINFO_TTL_S:
        return _State.apis
    got = json.loads(get(COLLINFO))
    apis = [str(c["cdx-api"]) for c in got if c.get("cdx-api")][:CRAWLS]
    _State.apis, _State.apis_at = apis, now
    return apis


def locate(url: str, get: Fetch) -> dict[str, str] | None:
    """The newest readable capture of ``url`` (``filename``, ``offset``,
    ``length``) in the newest ``CRAWLS`` crawls; None when none holds one.
    A failing index raises (the caller pauses Common Crawl)."""
    query = "?output=json&filter=status:200&url=" + urllib.parse.quote(url, safe="")
    for api in _apis(get):
        try:
            raw = get(api + query)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 404:  # "No Captures found" in this crawl
                continue
            raise
        best: dict[str, str] | None = None
        for line in raw.decode("utf-8", errors="replace").splitlines():
            try:
                cap = json.loads(line)
            except ValueError:
                continue
            mime = str(cap.get("mime", ""))
            if str(cap.get("status")) != "200" or "html" not in mime:
                continue
            if best is None or str(cap.get("timestamp")) > str(best.get("timestamp")):
                best = cap
        if best and best.get("filename"):
            return best
    return None


def payload(record: bytes) -> bytes:
    """The HTML of one gzip WARC response record: after the WARC headers
    and the HTTP headers, gunzipped when the site sent it compressed."""
    warc = feeds.gunzip(record, feeds.MAX_BYTES * 4)
    parts = warc.split(b"\r\n\r\n", 2)
    if len(parts) < 3 or not parts[1].startswith(b"HTTP/"):
        raise ValueError("not a WARC response record")
    body = parts[2]
    if body[:2] == b"\x1f\x8b":
        body = feeds.gunzip(body, feeds.MAX_BYTES * 4)
    return body[: feeds.MAX_BYTES]


def read(url: str, get: Fetch, rng: RangeFetch | None = None) -> Extract:
    """``url`` from its Common Crawl copy. Raises ``NoCrawlCopy`` when the
    archive has no readable copy, any other error when it cannot be asked."""
    from workgraph.agents.study.siteindex_render import refuse_block

    if time.monotonic() < _State.down_until:
        raise NoCrawlCopy("Common Crawl paused after an index failure")
    try:
        cap = locate(url, get)
    except Exception:
        _State.down_until = time.monotonic() + PAUSE_S
        raise
    if cap is None:
        raise NoCrawlCopy("no Common Crawl copy")
    first, size = int(cap["offset"]), int(cap["length"])
    if size <= 0 or size > MAX_RECORD:
        raise NoCrawlCopy("Common Crawl record too large")
    raw = (rng or _range)(DATA + cap["filename"], first, first + size - 1)
    ex = extract(url, payload(raw).decode("utf-8", errors="replace"))
    refuse_block(url, ex.title)  # the crawler met the bot check too
    if len(ex.text) < MIN_TEXT:
        raise NoCrawlCopy("Common Crawl copy is empty")
    return ex
