# SPDX-License-Identifier: Apache-2.0
"""Build the inbox: read every queue, drop stale snapshot lines, merge, archive,
order (ADR-0109); and render it as a table, JSON, one session line or the
weekly digest."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.inbox import store
from workgraph.agents.inbox.model import DEFECT, PRIORITY_NAMES, Item, group, merge
from workgraph.agents.inbox.sources import (
    BROKEN,
    SOURCES,
    STALE_PREFIX,
    Read,
    read_one,
)

INBOX_COMMAND = "workgraph agents inbox"
SESSION_TOP = 3
TITLE_CUT = 70


def _stamp(now: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(now))


@dataclass
class Inbox:
    items: list[Item]  # merged, archive applied, ordered
    reads: list[Read]
    at: str
    stale: int = 0  # hub-review lines whose item left its queue
    archived_now: int = 0
    archived_total: int = 0
    raw: int = 0  # items read, before stale lines and merging
    hidden: int = 0  # merged items the archive hides
    notes: list[str] = field(default_factory=list)

    @property
    def merged(self) -> int:
        """Items folded into another one (the same item in several queues)."""
        return self.raw - self.stale - len(self.items) - self.hidden

    def to_json(self) -> dict[str, Any]:
        return {
            "at": self.at,
            "count": len(self.items),
            "read": self.raw,
            "stale": self.stale,
            "merged": self.merged,
            "archived": {
                "now": self.archived_now,
                "hidden": self.hidden,
                "total": self.archived_total,
            },
            "by_priority": dict(Counter(i.priority_name for i in self.items)),
            "queues": [r.to_json() for r in self.reads],
            "items": [i.to_json() for i in self.items],
        }


def _liveness(paths: HubPaths) -> list[Item]:
    """The session hook's "interval jobs stopped" line, as items."""
    from workgraph.agents.health.liveness import session_lines

    return [
        Item(
            "jobs",
            f"liveness:{n}",
            line,
            DEFECT,
            0.0,
            "workgraph agents schedule status",
        )
        for n, line in enumerate(session_lines(paths))
    ]


def drop_stale(items: list[Item], read_ok: set[str]) -> tuple[list[Item], int]:
    """Hub-review lines name items of other queues; when that queue was read
    and no longer has the item, the snapshot line is stale."""
    live = {k for i in items if i.source != "hub-review" for k in i.keys}
    kept, stale = [], 0
    for item in items:
        named = next(
            (k for k in item.keys[1:] for p in STALE_PREFIX if k.startswith(p)), ""
        )
        queue = next((q for p, q in STALE_PREFIX.items() if named.startswith(p)), "")
        if (
            item.source == "hub-review"
            and named
            and queue in read_ok
            and named not in live
        ):
            stale += 1
            continue
        kept.append(item)
    return kept, stale


def build(
    paths: HubPaths,
    *,
    now: float | None = None,
    fast: bool = False,
    names: Iterable[str] = (),
    hook: bool = False,
    archive: bool = True,
) -> Inbox:
    """``fast`` takes the slow queues from the cache (the session hook);
    ``names`` reads only those queues; ``hook`` adds the liveness check."""
    now = time.time() if now is None else now
    stamp = _stamp(now)
    want = set(names)
    cached_at, cache = store.load_cache(paths) if fast else ("", {})
    reads: list[Read] = []
    for src in SOURCES:
        if want and src.name not in want:
            continue
        if fast and src.slow:
            if src.name in cache:
                reads.append(Read(src.name, cache[src.name], cached_at=cached_at))
            else:
                reads.append(
                    Read(src.name, [], error=f"not read yet: `{INBOX_COMMAND}`")
                )
            continue
        reads.append(read_one(src, paths, now))
    if hook:
        try:
            extra = _liveness(paths)
        except BROKEN:  # never let a check break the session start
            extra = []
        if extra:
            reads.append(Read("jobs-liveness", extra))
    if not fast and not want:
        slow = {s.name for s in SOURCES if s.slow}
        good = {r.name: r.items for r in reads if r.name in slow and not r.error}
        if good:
            store.save_cache(paths, stamp, good)
    items = [i for r in reads for i in r.items]
    kept, stale = drop_stale(items, {r.name for r in reads if not r.error})
    merged = merge(kept)
    visible, moved = merged, 0
    if archive:
        visible, moved = store.apply_archive(
            paths, merged, store.load_config(paths), stamp
        )
    total = sum(
        1 for r in store.load_archive(paths).values() if not r.get("restored_at")
    )
    return Inbox(
        visible,
        reads,
        stamp,
        stale,
        moved,
        total,
        len(items),
        hidden=len(merged) - len(visible),
    )


def refresh(paths: HubPaths, *, now: float | None = None) -> Inbox:
    """A full read (writes the cache of slow queues) and the weekly digest
    when it is due. ``agents sync`` calls it with the hub review."""
    now = time.time() if now is None else now
    box = build(paths, now=now)
    if store.digest_due(paths, now):
        store.write_digest(paths, render_digest(box))
    return box


# ---- render -------------------------------------------------------------------------
def _cut(text: str, n: int = TITLE_CUT) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _age(days: float) -> str:
    return f"{days:.0f}d" if days >= 1 else "<1d"


def queue_line(box: Inbox) -> str:
    parts = []
    for r in box.reads:
        if r.error:
            parts.append(f"{r.name} ? ({r.error})")
        else:
            when = f" (cached {r.cached_at})" if r.cached_at else ""
            parts.append(f"{r.name} {r.count}{when}")
    return "Queues: " + " · ".join(parts)


def render_table(box: Inbox, items: list[Item], limit: int = 25) -> str:
    shown = items if limit <= 0 else items[:limit]
    out = [
        f"Inbox: {len(items)} item(s) wait for you ({box.raw} read; "
        f"{box.merged} merged "
        f"duplicate(s), {box.stale} stale hub-review line(s), {box.hidden} archived).",
        "",
    ]
    for n, i in enumerate(shown, 1):
        also = f" (+{', '.join(i.sources[1:])})" if len(i.sources) > 1 else ""
        out.append(
            f"{n:4}  {i.priority_name:<8} {_age(i.age_days):>5}  {i.source}{also}  "
            f"{_cut(i.title, 110)}"
        )
        out.append(f"{'':21}-> {i.command}")
    if len(shown) < len(items):
        out += [
            "",
            f"Showing {len(shown)} of {len(items)}: "
            "--limit 0 for all, --json for data.",
        ]
    out += ["", queue_line(box)]
    out += box.notes
    return "\n".join(out)


def session_line(box: Inbox) -> str:
    """The one session-start line: the count and the top 3 rows, where rows of
    one queue, priority and kind are folded into one row with a count."""
    if not box.items:
        return ""
    top = "; ".join(
        f"{n}) [{g.lead.priority_name}] {_cut(g.title, 60)} (`{_cut(g.command, 80)}`)"
        for n, g in enumerate(group(box.items)[:SESSION_TOP], 1)
    )
    return (
        f"workgraph inbox: {len(box.items)} item(s) wait for you; top {SESSION_TOP}: "
        f"{top}. All: `{INBOX_COMMAND}`."
    )


def render_digest(box: Inbox, top: int = 20) -> str:
    items = box.items
    buckets = Counter(
        (
            "under 7 days"
            if i.age_days < 7
            else "7-30 days" if i.age_days < 30 else "over 30 days"
        )
        for i in items
    )
    out = [
        f"# Inbox weekly digest ({box.at})",
        "",
        f"{len(items)} item(s) wait for you; {box.hidden} archived "
        f"(`{INBOX_COMMAND} archive`). Nothing here was decided or deleted for you.",
        "",
        "## By priority",
        "",
    ]
    by = Counter(i.priority for i in items)
    out += [f"- {PRIORITY_NAMES[p]}: {by.get(p, 0)}" for p in sorted(PRIORITY_NAMES)]
    out += ["", "## By age", ""]
    out += [
        f"- {b}: {buckets.get(b, 0)}"
        for b in ("under 7 days", "7-30 days", "over 30 days")
    ]
    out += ["", "## By queue (each queue's own count)", ""]
    for r in box.reads:
        count = "unreadable: " + r.error if r.error else str(r.count)
        out.append(f"- {r.name}: {count}")
    out += ["", f"## Top {top}", ""]
    for n, i in enumerate(items[:top], 1):
        out.append(
            f"{n}. [{i.priority_name}] {_cut(i.title, 120)} ({_age(i.age_days)}, "
            f"{', '.join(i.sources)}) -> `{i.command}`"
        )
    return "\n".join(out) + "\n"
