# SPDX-License-Identifier: Apache-2.0
"""Public HTTP GET only, through study's SSRF guard (``feeds.public_url``).

No cookies, no logins, no form posts. Responses are capped (some company
boards are large JSON documents) and kept per source for ``refetch_hours``
in ``~/.agents/career/leads/cache/`` so a re-run never asks a board twice;
public board APIs ask for a few calls a day at most. A cache that may ask
again with the board's ETag / Last-Modified (``cached(..., if_changed=...)``,
the frequent "just posted" run) reuses its copy on a 304 Not Modified.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.hub import feeds
from workgraph.state import write_bytes_atomic

MAX_BYTES = 25_000_000
TIMEOUT_S = 30
UA = "Mozilla/5.0 (Macintosh) workgraph-career-leads/1.0"

Fetch = Callable[[str], bytes]


# a conditional GET: (body, validators); body None = 304 Not Modified
IfChanged = Callable[[str, str, str], tuple[bytes | None, dict[str, str]]]


def _get(url: str, extra: dict[str, str]) -> tuple[bytes, dict[str, str]]:
    """The body and the validators the board sent (ETag, Last-Modified)."""
    feeds.public_url(url)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json, application/rss+xml, "
            "application/xml;q=0.9, */*;q=0.5",
            "Accept-Encoding": "gzip",
            **extra,
        },
    )
    try:
        with feeds._OPENER.open(req, timeout=TIMEOUT_S) as resp:
            data: bytes = resp.read(MAX_BYTES + 1)
            encoding = resp.headers.get("Content-Encoding", "")
            found = {
                k.lower(): str(v)
                for k in ("ETag", "Last-Modified")
                if (v := resp.headers.get(k))
            }
    except http.client.HTTPException as exc:
        raise OSError(f"{url}: {type(exc).__name__}") from exc
    if len(data) > MAX_BYTES:
        raise ValueError("response too large")
    if encoding == "gzip" or data[:2] == b"\x1f\x8b":
        data = feeds.gunzip(data, MAX_BYTES * 2)
    return data, found


def http_get(url: str) -> bytes:
    return _get(url, {})[0]


def http_get_if_changed(
    url: str, etag: str = "", modified: str = ""
) -> tuple[bytes | None, dict[str, str]]:
    """GET with If-None-Match / If-Modified-Since; ``None`` = 304 Not Modified
    (the copy we hold is current: nothing is downloaded)."""
    extra = {}
    if etag:
        extra["If-None-Match"] = etag
    if modified:
        extra["If-Modified-Since"] = modified
    try:
        return _get(url, extra)
    except urllib.error.HTTPError as exc:
        if exc.code != 304:
            raise
        exc.close()  # it holds the connection
        return None, {}


@dataclass
class Stats:
    """What a cache asked the boards: requests sent, 304 answers."""

    asked: int = 0
    not_modified: int = 0


def _meta(path: Path) -> dict[str, str]:
    try:
        raw = json.loads(path.with_suffix(".meta").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def cached(
    cache: Path,
    max_age_s: float,
    get: Fetch = http_get,
    *,
    if_changed: IfChanged | None = None,
    stats: Stats | None = None,
) -> Fetch:
    """``get`` behind a per-URL file cache (owner-only). With ``if_changed``
    an expired copy is checked with the board's validators first: a 304
    reuses it (and keeps it ``max_age_s`` longer); without, as before."""

    def fetch(url: str) -> bytes:
        cache.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            cache.chmod(0o700)
        path = cache / (hashlib.sha256(url.encode()).hexdigest()[:24] + ".bin")
        if path.is_file() and time.time() - path.stat().st_mtime < max_age_s:
            return path.read_bytes()
        meta = path.with_suffix(".meta")
        if if_changed is None:
            data = get(url)
            write_bytes_atomic(path, data, mode=0o600)
            meta.unlink(missing_ok=True)  # its validators were for the old copy
            return data
        held = _meta(path) if path.is_file() else {}
        body, found = if_changed(
            url, held.get("etag", ""), held.get("last-modified", "")
        )
        if stats is not None:
            stats.asked += 1
        if body is None and path.is_file():
            if stats is not None:
                stats.not_modified += 1
            with contextlib.suppress(OSError):
                os.utime(path)  # confirmed current
            return path.read_bytes()
        data = get(url) if body is None else body  # a 304 with no copy: ask again
        write_bytes_atomic(path, data, mode=0o600)
        if found:
            write_bytes_atomic(meta, json.dumps(found).encode(), mode=0o600)
        else:
            meta.unlink(missing_ok=True)
        return data

    return fetch


def prune(cache: Path, keep_s: float = 3 * 86400) -> None:
    if not cache.is_dir():
        return
    for p in [*cache.glob("*.bin"), *cache.glob("*.meta")]:
        with contextlib.suppress(OSError):
            if time.time() - p.stat().st_mtime > keep_s:
                p.unlink()


ALIVE_BYTES = 512_000  # enough for the notice near the top of a job page

# What job sites show on a deleted or filled posting that still answers 200.
CLOSED_PHRASES = (
    "no longer accepting applications",
    "no longer accepting candidates",
    "job is no longer available",
    "job is no longer open",
    "job is no longer active",
    "job has expired",
    "job posting has expired",
    "job posting is no longer",
    "posting is no longer available",
    "posting has been closed",
    "position has been filled",
    "position has been closed",
    "position is no longer available",
    "role has been filled",
    "role is no longer available",
    "job you are looking for is no longer",
    "job you're looking for is no longer",
    "this job has been closed",
    "this job is closed",
    "applications are closed",
    "applications have closed",
)


def closed_page(url: str, final: str, text: str) -> bool:
    """A 200 answer that is really a deleted posting: the page says so, or
    the site sent us from the job to its error page or to the jobs list."""
    low = " ".join(text.lower().split())
    if any(p in low for p in CLOSED_PHRASES):
        return True
    a, b = urllib.parse.urlsplit(url), urllib.parse.urlsplit(final)
    if (a.netloc, a.path) == (b.netloc, b.path):
        return False
    if "error=true" in b.query:  # Greenhouse
        return True
    old, new = a.path.rstrip("/"), b.path.rstrip("/")
    return a.netloc == b.netloc and len(new) < len(old) and old.startswith(new)


def alive(url: str, opener: Callable[..., Any] | None = None) -> bool | None:
    """True when the job page answers with the posting; False when it is
    gone (404, 410, a "no longer accepting applications" page, or a
    redirect to the jobs list); None = unsure (bot wall, rate limit, down)."""
    try:
        feeds.public_url(url)
    except ValueError:
        return False
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "text/html,*/*;q=0.5"}
    )
    try:
        with (opener or feeds._OPENER.open)(req, timeout=15) as resp:
            final = str(getattr(resp, "geturl", lambda: url)() or url)
            data = resp.read(ALIVE_BYTES)
    except urllib.error.HTTPError as exc:
        exc.close()  # it holds the connection
        if exc.code in (404, 410):
            return False
        return None  # 403/405/429: the site refuses bots, not "gone"
    except (OSError, http.client.HTTPException, ValueError):
        return None
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else ""
    return not closed_page(url, final, text)
