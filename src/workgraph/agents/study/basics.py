# SPDX-License-Identifier: Apache-2.0
"""Basics first: the prerequisites each concept builds on, and which you lack.

Every pack opens with a primer (``generate.primer``) whose "Prerequisites"
section names the basics the concept needs. They land in ``basics.json``:

- ``new``     seen in a primer, not rated yet
- ``gap``     you do not know it (you said so, or a quiz on a pack that needs it
              went badly): a later study day teaches it as a beginner pack
- ``studied`` a beginner pack on it was written
- ``known``   you know it: never scheduled

A gap becomes the day's concept at most every ``basics_every`` study days, so
the interview track keeps moving while the foundations catch up.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import study_dir

STATUSES = ("new", "gap", "studied", "known")
MAX_PREREQS = 6
_HEAD = re.compile(r"^#{2,4}\s+(.+?)\s*$")
_BULLET = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+(.+)$")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_SPLIT = re.compile(":| [-\u2013\u2014] ")  # name: text, name - text


def basics_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "basics.json"


def load(paths: HubPaths) -> dict[str, Any]:
    path = basics_path(paths)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data.get("items"), dict):
                return dict(data)
        except (ValueError, OSError):
            pass
    return {"items": {}}


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = basics_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def key(name: str) -> str:
    return " ".join(name.lower().split())


def parse_prereqs(md: str) -> list[str]:
    """Names in the primer's "Prerequisites" section: the bold part of each
    bullet, else the text before the first colon or dash."""
    out: list[str] = []
    inside = False
    for line in md.splitlines():
        head = _HEAD.match(line)
        if head:
            inside = head.group(1).strip().lower().startswith("prerequisite")
            continue
        if not inside:
            continue
        item = _BULLET.match(line)
        if not item:
            continue
        text = item.group(1).strip()
        bold = _BOLD.search(text)
        name = bold.group(1) if bold else _SPLIT.split(text)[0]
        name = name.strip().strip("*_`.:").strip()
        seen = {key(n) for n in out}
        if 1 < len(name) <= 60 and key(name) not in seen:
            out.append(name)
    return out[:MAX_PREREQS]


def record(data: dict[str, Any], names: list[str], pack: str, day: dt.date) -> int:
    """Add a pack's prerequisites; returns how many were new."""
    added = 0
    for name in names:
        k = key(name)
        item = data["items"].get(k)
        if item is None:
            item = data["items"][k] = {
                "name": name,
                "status": "new",
                "first": day.isoformat(),
                "packs": [],
            }
            added += 1
        if pack not in item["packs"]:
            item["packs"].append(pack)
    return added


def mark(data: dict[str, Any], name: str, status: str, day: dt.date) -> dict[str, Any]:
    if status not in STATUSES:
        raise ValueError(f"status: one of {', '.join(STATUSES)}")
    k = key(name)
    item: dict[str, Any] = data["items"].setdefault(
        k, {"name": name.strip(), "first": day.isoformat(), "packs": []}
    )
    item["status"] = status
    item["changed"] = day.isoformat()
    return item


def flag_pack(data: dict[str, Any], pack: str, day: dt.date) -> list[str]:
    """A weak quiz answer on ``pack``: its unrated prerequisites become gaps."""
    out = []
    for item in data["items"].values():
        if pack in item.get("packs", []) and item.get("status", "new") == "new":
            item.update(status="gap", changed=day.isoformat(), why=f"quiz on {pack}")
            out.append(str(item["name"]))
    return out


def next_gap(data: dict[str, Any], done: set[str]) -> str | None:
    """The gap most packs need (then the oldest) that has no pack yet."""
    rows = [
        (-len(v.get("packs", [])), v.get("changed") or v.get("first", ""), v["name"])
        for k, v in data["items"].items()
        if v.get("status") == "gap" and k not in done
    ]
    return min(rows)[2] if rows else None


def due_today(history: list[dict[str, Any]], every: int) -> bool:
    """A basics day is allowed when none of the last ``every - 1`` days was one."""
    if every <= 0:
        return False
    recent = history[-(every - 1) :] if every > 1 else []
    return not any(h.get("source") == "basics" for h in recent)


def counts(data: dict[str, Any]) -> dict[str, int]:
    out: dict[str, int] = {s: 0 for s in STATUSES}
    for v in data["items"].values():
        out[v.get("status", "new")] = out.get(v.get("status", "new"), 0) + 1
    return out
