# SPDX-License-Identifier: Apache-2.0
"""One polite HTTP client for practice sites: paced, retried, JSON only.

Sites are read at a human pace (one request a second by default) and a
``429``/``5xx`` waits and retries, so a sync never looks like a burst.
"""

from __future__ import annotations

import gzip
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) workgraph-coding"

# (url, body or None, headers) -> parsed JSON; tests pass a fake
Transport = Callable[[str, bytes | None, dict[str, str]], Any]


class SiteError(RuntimeError):
    """The site refused or broke; the message says what to do."""


def urllib_transport(url: str, body: bytes | None, headers: dict[str, str]) -> Any:
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))


class Client:
    def __init__(
        self,
        transport: Transport = urllib_transport,
        pace_s: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        retries: int = 3,
    ) -> None:
        self.transport = transport
        self.pace_s = pace_s
        self.sleep = sleep
        self.retries = retries
        self.requests = 0
        self._last = 0.0

    def call(
        self, url: str, body: Any = None, headers: dict[str, str] | None = None
    ) -> Any:
        if not url.startswith("https://"):
            raise SiteError(f"refusing a non-https URL: {url}")
        hdrs = {"User-Agent": UA, "Accept": "application/json", **(headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        wait = 15.0
        for attempt in range(self.retries + 1):
            gap = self.pace_s - (time.monotonic() - self._last)
            if gap > 0 and self.requests:
                self.sleep(gap)
            self._last = time.monotonic()
            self.requests += 1
            try:
                return self.transport(url, data, hdrs)
            except urllib.error.HTTPError as exc:
                exc.close()
                if exc.code in (401, 403):
                    raise SiteError(
                        f"{url.split('/')[2]} refused the request (HTTP {exc.code}): "
                        "sign in again in your browser, then sync"
                    ) from exc
                if (exc.code != 429 and exc.code < 500) or attempt == self.retries:
                    raise SiteError(f"{url.split('/')[2]}: HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                if attempt == self.retries:
                    raise SiteError(f"{url.split('/')[2]}: {exc}") from exc
            self.sleep(wait)
            wait *= 2
        raise SiteError(f"{url}: no answer")  # pragma: no cover - loop returns
