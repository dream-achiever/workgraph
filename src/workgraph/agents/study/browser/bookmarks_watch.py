# SPDX-License-Identifier: Apache-2.0
"""A bookmark you add today is read today (ADR-0077 §39.6).

The bookmark scan runs once a day (``bookmarks.SCAN_DAYS``), so a page you
bookmarked in the morning waited until the next day. ``scan`` now saves the
modification time of each browser's bookmarks file (``stamp``); every
scheduled run compares them (``changed``, a ``stat`` per file, nothing read)
and scans again when one changed. Firefox's ``places.sqlite`` also holds its
history and changes on every visit, so it is left to the daily scan.

``siteindex_newmarks`` then reads the sites of new bookmarks first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

NOISY = frozenset({"places.sqlite"})  # changes with every page you visit


def stamp(found: list[tuple[str, Path]]) -> dict[str, float]:
    """``{file: modification time}`` of the bookmark files worth watching."""
    out: dict[str, float] = {}
    for _, f in found:
        if f.name in NOISY:
            continue
        try:
            out[str(f)] = f.stat().st_mtime
        except OSError:
            continue
    return out


def changed(
    paths: HubPaths, home: Path | None = None, found: list[Any] | None = None
) -> bool:
    """Did a bookmarks file change since the last scan? False before the
    first scan (the daily scan does that one)."""
    from workgraph.agents.study.browser import bookmarks

    data = bookmarks.load(paths)
    saved = data.get("mtimes")
    if not isinstance(saved, dict) or not data.get("scanned"):
        return False
    if found is None:
        found = bookmarks.files(home or bookmarks.HOME(), bookmarks.profiles_for(paths))
    now = stamp(found)
    return any(saved.get(f) != t for f, t in now.items())
