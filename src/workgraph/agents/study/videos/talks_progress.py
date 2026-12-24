"""Per-channel progress of the YouTube talk finder (``study talks progress``).

For each followed channel: how many of its videos are done (a transcript in
your notes), still queued, failed, set aside as off your goals, or skipped
as Shorts. A talk queued before channels were kept has no channel until
``talks discover`` reads that channel's feed again (it fills the channel in);
until then it is counted under ``UNKNOWN``. Talks you added yourself are
counted under ``BY_HAND``.
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.videos import talks
from workgraph.agents.study.videos import talks_discover as disc

UNKNOWN = "(channel not known yet)"
BY_HAND = "(added by you)"
STATES = ("done", "queued", "failed", "off-goal", "shorts")


def channel_name(url: str, data: dict[str, Any]) -> str:
    """A channel's title from your subscriptions, else its @handle or id."""
    tail = url.rstrip("/").rsplit("/", 1)[-1]
    cid = tail if tail.startswith("UC") else str(data["ids"].get(url) or "")
    sub = data["subs"].get(cid) if cid else None
    title = str(sub.get("title") or "") if isinstance(sub, dict) else ""
    return title or tail


def _blank(key: str, name: str) -> dict[str, Any]:
    return {"channel": key, "name": name, "videos": 0, **dict.fromkeys(STATES, 0)}


def progress(
    paths: HubPaths, mode: str = "defaults", match: str = "", every: bool = False
) -> list[dict[str, Any]]:
    """One row per channel, most videos first. ``match``: only channels whose
    name or address contains it; ``every``: also followed channels with no
    video yet. ``share``: done / (done + queued + failed)."""
    data = disc._load(paths)
    rows: dict[str, dict[str, Any]] = {}

    def row(key: str) -> dict[str, Any]:
        if key not in rows:
            name = key if key in (UNKNOWN, BY_HAND) else channel_name(key, data)
            rows[key] = _blank(key, name)
        return rows[key]

    counted: set[str] = set()
    for t in talks.load(paths):
        key = str(t.get("channel") or "") or (
            UNKNOWN if t.get("source") == "channel" else BY_HAND
        )
        state = str(t.get("state") or "queued")
        r = row(key)
        r[state if state in STATES else "queued"] += 1
        r["videos"] += 1
        counted.add(t["url"])
    for url, seen in data["seen"].items():
        if url in counted or not isinstance(seen, dict) or not seen.get("channel"):
            continue
        verdict = str(seen.get("verdict") or "")
        state = "shorts" if verdict == "short" else "off-goal"
        r = row(str(seen["channel"]))
        r[state] += 1
        r["videos"] += 1
    if every:
        for ch in disc.channels(paths, mode):
            row(ch)
    needle = match.strip().lower()
    out = [
        r
        for r in rows.values()
        if not needle or needle in r["name"].lower() or needle in r["channel"].lower()
    ]
    for r in out:
        todo = r["done"] + r["queued"] + r["failed"]
        r["share"] = round(r["done"] / todo, 3) if todo else 0.0
    return sorted(out, key=lambda r: (-r["videos"], r["name"].lower()))
