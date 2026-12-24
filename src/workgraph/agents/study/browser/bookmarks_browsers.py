# SPDX-License-Identifier: Apache-2.0
"""Safari and Firefox bookmarks, beside the Chromium ones (ADR-0077 §39).

``bookmarks.scan`` reads Chrome, Brave, Edge, Arc and Chromium through their
JSON ``Bookmarks`` files. Anyone on a Mac may keep bookmarks elsewhere:

- **Safari**: ``~/Library/Safari/Bookmarks.plist`` (a binary property list).
  macOS protects that folder: the app running workgraph (Terminal, iTerm,
  the IDE) needs Full Disk Access, otherwise it is skipped with a reason;
- **Firefox**: ``places.sqlite`` of every profile, opened read-only and
  immutable, so a running Firefox is fine.

Both give the same rows as the Chromium reader: ``{title, url, folder, added,
position}``.
"""

from __future__ import annotations

import datetime as dt
import plistlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from workgraph import state as _state

SAFARI = Path("Library/Safari/Bookmarks.plist")
FIREFOX = Path("Library/Application Support/Firefox/Profiles")
_SAFARI_SKIP = {"History", "com.apple.ReadingList"}  # not bookmarks you made


def files(home: Path) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    with_safari = home / SAFARI
    try:
        if with_safari.is_file():
            out.append(("Safari", with_safari))
    except PermissionError:
        pass
    root = home / FIREFOX
    if root.is_dir():
        for prof in sorted(root.iterdir()):
            f = prof / "places.sqlite"
            if f.is_file():
                out.append(("Firefox", f))
    return out


def is_other(path: Path) -> bool:
    return path.name in ("Bookmarks.plist", "places.sqlite")


def read_rows(path: Path) -> list[dict[str, Any]]:
    if path.name == "Bookmarks.plist":
        return safari(path)
    if path.name == "places.sqlite":
        return firefox(path)
    return []


def safari(path: Path) -> list[dict[str, Any]]:
    try:
        with path.open("rb") as fh:
            root = plistlib.load(fh)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return []  # no Full Disk Access, or not a property list

    def walk(node: Any, folder: str, pos: int) -> Iterator[dict[str, Any]]:
        if not isinstance(node, dict):
            return
        kind = node.get("WebBookmarkType")
        if kind == "WebBookmarkTypeLeaf" and node.get("URLString"):
            title = (node.get("URIDictionary") or {}).get("title") or ""
            yield {
                "title": str(title),
                "url": str(node["URLString"]),
                "folder": folder,
                "added": "",
                "position": pos,
            }
            return
        name = str(node.get("Title") or "")
        if name in _SAFARI_SKIP:
            return
        label = "Favourites" if name == "BookmarksBar" else name
        sub = f"{folder}/{label}".strip("/") if label else folder
        for i, child in enumerate(node.get("Children") or []):
            yield from walk(child, sub, i)

    return list(walk(root, "", 0))


def firefox(path: Path) -> list[dict[str, Any]]:
    try:
        con = _state.connect(path, immutable=True, timeout_s=5)
    except sqlite3.Error:
        return []
    try:
        folders = {
            r[0]: (r[1], str(r[2] or ""))
            for r in con.execute(
                "SELECT id, parent, title FROM moz_bookmarks WHERE type=2"
            )
        }
        rows = con.execute(
            "SELECT b.parent, b.position, b.title, b.dateAdded, p.url "
            "FROM moz_bookmarks b JOIN moz_places p ON p.id=b.fk WHERE b.type=1"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()

    def folder_of(fid: int) -> str:
        names: list[str] = []
        seen: set[int] = set()
        while fid in folders and fid not in seen:
            seen.add(fid)
            parent, title = folders[fid]
            if title:
                names.append(title)
            fid = parent
        return "/".join(reversed(names))

    out = []
    for parent, pos, title, added, url in rows:
        if not str(url or "").startswith(("http://", "https://")):
            continue
        day = ""
        if added:
            day = (
                dt.datetime.fromtimestamp(int(added) / 1_000_000, dt.UTC)
                .date()
                .isoformat()
            )
        out.append(
            {
                "title": str(title or ""),
                "url": str(url),
                "folder": folder_of(parent),
                "added": day,
                "position": int(pos or 0),
            }
        )
    return out
