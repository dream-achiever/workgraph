# SPDX-License-Identifier: Apache-2.0
"""Public HTTP GET only, through study's SSRF guard (``feeds.public_url``).

No cookies, no logins, no form posts. Responses are capped (some company
boards are large JSON documents) and kept per source for ``refetch_hours``
in ``~/.agents/career/leads/cache/`` so a re-run never asks a board twice;
public board APIs ask for a few calls a day at most.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.study import feeds

MAX_BYTES = 25_000_000
TIMEOUT_S = 30
UA = "Mozilla/5.0 (Macintosh) workgraph-career-leads/1.0"

Fetch = Callable[[str], bytes]


def http_get(url: str) -> bytes:
    feeds.public_url(url)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json, application/rss+xml, "
            "application/xml;q=0.9, */*;q=0.5",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with feeds._OPENER.open(req, timeout=TIMEOUT_S) as resp:
            data: bytes = resp.read(MAX_BYTES + 1)
            encoding = resp.headers.get("Content-Encoding", "")
    except http.client.HTTPException as exc:
        raise OSError(f"{url}: {type(exc).__name__}") from exc
    if len(data) > MAX_BYTES:
        raise ValueError("response too large")
    if encoding == "gzip" or data[:2] == b"\x1f\x8b":
        data = feeds.gunzip(data, MAX_BYTES * 2)
    return data


def cached(cache: Path, max_age_s: float, get: Fetch = http_get) -> Fetch:
    """``get`` behind a per-URL file cache (owner-only)."""

    def fetch(url: str) -> bytes:
        cache.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            cache.chmod(0o700)
        path = cache / (hashlib.sha256(url.encode()).hexdigest()[:24] + ".bin")
        if path.is_file() and time.time() - path.stat().st_mtime < max_age_s:
            return path.read_bytes()
        data = get(url)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.chmod(0o600)
        tmp.replace(path)
        return data

    return fetch


def prune(cache: Path, keep_s: float = 3 * 86400) -> None:
    if not cache.is_dir():
        return
    for p in cache.glob("*.bin"):
        with contextlib.suppress(OSError):
            if time.time() - p.stat().st_mtime > keep_s:
                p.unlink()


def alive(url: str, opener: Callable[..., Any] | None = None) -> bool | None:
    """True/False when the job page answers/is gone (404, 410); None = unsure."""
    try:
        feeds.public_url(url)
    except ValueError:
        return False
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
    try:
        with (opener or feeds._OPENER.open)(req, timeout=15):
            return True
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return False
        return None  # 403/405/429: the site refuses HEAD or bots, not "gone"
    except (OSError, http.client.HTTPException):
        return None
