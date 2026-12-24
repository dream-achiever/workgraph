# SPDX-License-Identifier: Apache-2.0
"""Is today's study pack whole? (ADR-0104)

Two answers from the same facts:

* :func:`due_pack` is the ``study`` job's output contract (``schedule``):
  the latest study day that is due has its pack (``pack.json`` + PDF). The
  tick only starts the background writer, so the proof is the day, not the
  tick's own files.
* :func:`today` is the feature's ``complete`` check (``health status``):
  today's pack exists in Markdown and PDF, passes all 8 gate checks, has
  every section filled, and every answer cites a page (your index first).
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub.complete import (
    Context,
    Verdict,
    complete,
    incomplete,
    skipped,
)

NAME = "study"
LOOK_BACK_DAYS = 14
SECTIONS = ("one_liner", "why_it_matters", "key_points", "primer", "questions")


def _office(paths: HubPaths) -> Any:
    from workgraph.agents.health.run import _office as office

    return office(paths)


def _close(paths: HubPaths) -> dt.time | None:
    from workgraph.agents.health.run import _close as close

    return close(paths)


def pack_dir(paths: HubPaths, day: dt.date) -> Path | None:
    folder = paths.agents_dir / "study" / "packs"
    found = sorted(folder.glob(f"{day.isoformat()}-*/pack.json"))
    return found[-1].parent if found else None


def due_day(paths: HubPaths, now: dt.datetime) -> dt.date | None:
    """The latest office day whose pack must exist by ``now`` (today only
    once model hours have closed)."""
    office, close = _office(paths), _close(paths)
    for back in range(LOOK_BACK_DAYS):
        day = now.date() - dt.timedelta(days=back)
        if office(day):
            continue
        if back == 0 and close is not None and now.time() < close:
            continue
        return day
    return None


def due_pack(path: Path, now: dt.datetime | None = None) -> str:
    """Output contract of the ``study`` job; ``path`` is ``~/.agents/study``."""
    paths = HubPaths(home=path.parent.parent)
    now = now or clock.local()
    day = due_day(paths, now)
    if day is None:
        return ""
    found = pack_dir(paths, day)
    if found is None:
        return f"no pack for {day} (packs/{day}-*/pack.json)"
    if not (found / "study.pdf").is_file():
        return f"{found.name}: no study.pdf"
    return ""


def sections(pack: dict[str, Any]) -> list[str]:
    """Names of the promised sections that are empty."""
    empty = [s for s in SECTIONS if not pack.get(s)]
    for n, q in enumerate(pack.get("questions") or [], 1):
        if isinstance(q, dict) and not str(q.get("answer_md") or "").strip():
            empty.append(f"Q{n} answer")
    p = pack.get("primer")
    if isinstance(p, dict) and not str(p.get("answer_md") or "").strip():
        empty.append("primer text")
    return empty


def untraced(pack: dict[str, Any]) -> list[str]:
    """The primer and answers that cite no page (``check.evidence`` url)."""
    out = []
    items = [("primer", pack.get("primer"))] + [
        (f"Q{n}", q) for n, q in enumerate(pack.get("questions") or [], 1)
    ]
    for name, item in items:
        c = item.get("check") if isinstance(item, dict) else None
        ev = (c.get("evidence") or []) if isinstance(c, dict) else []
        if not any(isinstance(e, dict) and e.get("url") for e in ev):
            out.append(name)
    return out


def verdict(paths: HubPaths, now: dt.datetime) -> Verdict:
    from workgraph.agents.study.core.packs import load_pack
    from workgraph.agents.study.pack import gate

    day = now.date()
    found = pack_dir(paths, day)
    if found is None:
        off = _office(paths)(day)
        if off:
            return skipped(NAME, f"not due today: {off}")
        close = _close(paths)
        if close is not None and now.time() < close:
            return skipped(NAME, f"not due yet: model hours close at {close:%H:%M}")
        return incomplete(NAME, f"no pack for {day}")
    pack = load_pack(found)
    earlier = []
    for d in sorted(found.parent.glob("20??-??-??-*/pack.json")):
        if d.parent.name < found.name:
            try:
                earlier.append(str(load_pack(d.parent).get("concept") or ""))
            except (OSError, ValueError):
                continue
    why = [
        f"gate {r.check}" + (f" ({r.detail[:80]})" if r.detail else "")
        for r in gate.run(pack, earlier, found)
        if not r.ok
    ]
    if empty := sections(pack):
        why.append("empty: " + ", ".join(empty[:6]))
    if pack.get("index_first") and (bare := untraced(pack)):
        why.append("no page cited: " + ", ".join(bare[:6]))
    return incomplete(NAME, "; ".join(why)) if why else complete(NAME)


def today(ctx: Context) -> Verdict:
    return verdict(ctx.paths, ctx.now)
