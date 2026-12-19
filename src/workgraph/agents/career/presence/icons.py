# SPDX-License-Identifier: Apache-2.0
"""Brand logos for the profile graphics, from Simple Icons (CC0, ADR-0091).

One pinned version from the free jsDelivr CDN, fetched once and cached in
``presence/icons/`` so the graphics stay the same from run to run and work
offline after the first sync. Only the path data is kept; the graphics draw
it white on a tile of the brand colour, so it reads on light and dark pages.
A logo that cannot be fetched is simply left out (the tile keeps its name).
"""

from __future__ import annotations

import re
import urllib.request
from collections.abc import Callable
from pathlib import Path

from workgraph.state import write_text_atomic

VERSION = "16.36.0"
CDN = f"https://cdn.jsdelivr.net/npm/simple-icons@{VERSION}/icons"
TIMEOUT_S = 10
_SLUG = re.compile(r"^[a-z0-9]+$")
_PATH = re.compile(r'<path[^>]*\sd="([^"]+)"')

Fetch = Callable[[str], bytes]


def _download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "workgraph"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        data: bytes = resp.read(200_000)
    return data


def path_data(slug: str, cache: Path, fetch: Fetch | None = None) -> str:
    """The SVG path (24x24 view box) of ``slug``; "" when unknown or offline."""
    if not slug or not _SLUG.match(slug):
        return ""
    f = cache / f"{VERSION}-{slug}.path"
    if f.is_file():
        return f.read_text("utf-8")
    get = fetch or _download
    try:
        raw = get(f"{CDN}/{slug}.svg")
    except (OSError, ValueError):
        return ""
    m = _PATH.search(raw.decode("utf-8", "replace"))
    if not m:
        return ""
    cache.mkdir(parents=True, exist_ok=True)
    write_text_atomic(f, m.group(1))
    return m.group(1)
