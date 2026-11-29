# SPDX-License-Identifier: Apache-2.0
"""Conditional GET for pages read before (ADR-0077 §39, goal crawl).

A page kept with an ``ETag`` or ``Last-Modified`` is asked for again with
``If-None-Match`` / ``If-Modified-Since``: a ``304 Not Modified`` costs the
site almost nothing and the index keeps its copy. Public pages only: a
signed-in or browser-rendered read goes through its own fetch.
"""

from __future__ import annotations

import http.client
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from workgraph.agents.study import feeds


@dataclass
class Got:
    body: bytes | None  # None: not modified
    etag: str = ""
    modified: str = ""


Conditional = Callable[[str, str, str], Got]


def get(url: str, etag: str = "", modified: str = "") -> Got:
    feeds.public_url(url)
    headers = {
        "User-Agent": feeds.UA,
        "Accept": "text/html, application/xhtml+xml;q=0.9, */*;q=0.5",
        "Accept-Encoding": "gzip",
    }
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    req = urllib.request.Request(url, headers=headers)
    try:
        with feeds._OPENER.open(req, timeout=feeds.TIMEOUT_S) as resp:
            data: bytes = resp.read(feeds.MAX_BYTES + 1)
            enc = resp.headers.get("Content-Encoding", "")
            tag = resp.headers.get("ETag", "") or ""
            mod = resp.headers.get("Last-Modified", "") or ""
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return Got(None, etag, modified)
        raise
    except http.client.HTTPException as exc:
        raise OSError(f"{url}: {type(exc).__name__}") from exc
    if len(data) > feeds.MAX_BYTES:
        raise ValueError("response too large")
    if enc == "gzip" or data[:2] == b"\x1f\x8b":
        data = feeds.gunzip(data, feeds.MAX_BYTES * 4)
    return Got(data, tag[:200], mod[:100])
